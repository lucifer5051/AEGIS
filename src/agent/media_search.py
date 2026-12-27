"""Play a video: search YouTube with yt-dlp, then open the watch page.

A play request never touches the screen. SAGE does not open a media app and
work its window, and it never calls a snapshot or screen-control tool: it asks
``yt-dlp`` for the top search result (search only, never a download), and the
answer is a plain watch URL that the desktop layer opens in the browser the
user named, behind the usual single approval.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: Pinned in pyproject.toml; a floating yt-dlp changes extraction behaviour
#: weekly, and a play request that worked yesterday must keep working.
YTDLP_PIN = "2025.12.8"

#: Hard ceiling for the search. A hang here must not hold the turn open.
SEARCH_TIMEOUT_SECONDS = 25

_WATCH_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be")

_BROWSER_WORDS = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "brave": "brave",
    "neo": "neo",
    "browseros": "neo",
    "browseros neo": "neo",
}

_PLAY_RE = re.compile(
    r"^\s*(?:hey\s+)?(?:sage[,\s]+)?(?:please\s+)?"
    r"(?:can you\s+|could you\s+|would you\s+)?"
    r"(?:play|put on|open and play|start playing|watch)\s+(?P<rest>.+?)\s*[.!?]*\s*$",
    re.IGNORECASE,
)

#: Words that mean "a video" only when they stand alone ("play something").
_VAGUE_QUERIES = {"something", "something nice", "music", "a song", "some music", "videos", "a video"}


@dataclass(frozen=True)
class PlayRequest:
    """A parsed play request: what to play, and where."""

    original: str
    query: str
    browser: str = "browser"
    explicit_browser: bool = False
    site: str = "youtube"


@dataclass(frozen=True)
class PlayResult:
    """Outcome of the search that turns a play request into a URL."""

    request: PlayRequest
    url: str = ""
    title: str = ""
    duration: Optional[int] = None
    channel: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.url) and not self.error


def _is_browser_name(candidate: str) -> bool:
    """True when the trailing word names a browser the alias map knows."""
    try:
        from src.desktop.browser_resolver import (
            is_generic_browser_word,
            known_browser_names,
        )

        return is_generic_browser_word(candidate) or candidate in known_browser_names()
    except Exception:  # pragma: no cover - resolver import must never break parsing
        return False


def _split_browser(rest: str) -> tuple[str, str, bool]:
    """Pull a trailing "in <browser>" / "on <browser>" off the query."""
    text = re.sub(r"\s+", " ", rest).strip()
    matches = list(re.finditer(r"\s+(?:in|on|with|using)\s+", text, re.IGNORECASE))
    for match in reversed(matches):
        candidate = re.sub(r"\s+", " ", text[match.end() :]).strip().strip(".,!?").lower()
        candidate = re.sub(r"^the\s+", "", candidate)
        if not re.fullmatch(r"[a-z0-9 .]+", candidate):
            continue
        if candidate in _BROWSER_WORDS or _is_browser_name(candidate):
            query = text[: match.start()].strip(" ,")
            if query:
                return query, _BROWSER_WORDS.get(candidate, candidate), True
    return text, "browser", False


_SITE_PHRASE_RE = re.compile(r"(?:^|\s)(?:in|on|from)\s+youtube(?=\s|$)", re.IGNORECASE)


def _strip_site_phrase(query: str) -> str:
    """Drop a "in youtube" / "on youtube" phrase from the search query."""
    stripped = _SITE_PHRASE_RE.sub(" ", query)
    return re.sub(r"\s+", " ", stripped).strip(" ,")


def parse_play_request(text: str) -> Optional[PlayRequest]:
    """Return the play request in *text*, or ``None`` when it is not one.

    Only an imperative opening word counts ("play", "put on", "watch"). A
    question about playing ("how do I play ...") is not a request to act.
    """
    if not text or "?" in text.strip()[:1]:
        return None
    match = _PLAY_RE.match(text or "")
    if not match:
        return None
    rest = match.group("rest").strip()
    if not rest:
        return None
    lowered = rest.lower()
    if lowered.startswith(("how ", "why ", "what ", "which ", "where ")):
        return None
    query, browser, explicit = _split_browser(rest)
    query = _strip_site_phrase(query).strip(" \"'")
    if not query:
        return None
    return PlayRequest(original=text, query=query, browser=browser, explicit_browser=explicit, site="youtube")


def _ytdlp_json(query: str, timeout: int = SEARCH_TIMEOUT_SECONDS) -> dict:
    """Top search result for *query*, search only (``ytsearch1:``, no download)."""
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        f"ytsearch1:{query}",
        "--dump-single-json",
        "--flat-playlist",
        "--no-playlist",
        "--no-warnings",
        "--no-call-home",
        "--socket-timeout",
        "15",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(detail[-1] if detail else f"yt-dlp exited with {proc.returncode}")
    return json.loads(proc.stdout or "{}")


def _entries(payload: dict) -> List[dict]:
    entries = payload.get("entries")
    if entries is None:
        return [payload] if payload.get("id") or payload.get("url") else []
    return [entry for entry in entries if isinstance(entry, dict)]


def _watch_url(entry: dict) -> str:
    for key in ("webpage_url", "original_url"):
        candidate = str(entry.get(key) or "").strip()
        if candidate and urlparse(candidate).netloc.lower().endswith(_WATCH_HOSTS):
            return candidate
    url = str(entry.get("url") or "").strip()
    if url.startswith("http") and urlparse(url).netloc.lower().endswith(_WATCH_HOSTS):
        return url
    video_id = str(entry.get("id") or "").strip()
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else ""


def search_top_video(
    query: str,
    *,
    runner: Callable[..., dict] = _ytdlp_json,
) -> PlayResult:
    """Search only: the top hit's watch URL, never a download."""
    request = PlayRequest(original=query, query=query)
    try:
        payload = runner(query)
    except subprocess.TimeoutExpired:
        return PlayResult(request, error=f"The video search timed out after {SEARCH_TIMEOUT_SECONDS}s.")
    except FileNotFoundError:
        return PlayResult(request, error="yt-dlp is not installed, so SAGE cannot search for videos.")
    except Exception as exc:  # noqa: BLE001 - surfaced to the user as text
        logger.info("video search failed for %r", query, exc_info=True)
        return PlayResult(request, error=f"Could not search for videos: {exc}")
    entries = _entries(payload or {})
    if not entries:
        return PlayResult(request, error=f'No video found for "{query}".')
    entry = entries[0]
    url = _watch_url(entry)
    if not url:
        return PlayResult(request, error=f'No playable result for "{query}".')
    return PlayResult(
        request,
        url=url,
        title=str(entry.get("title") or "").strip(),
        duration=entry.get("duration") if isinstance(entry.get("duration"), (int, float)) else None,
        channel=str(entry.get("channel") or entry.get("uploader") or "").strip(),
    )


def resolve_play_request(
    text: str,
    *,
    runner: Callable[..., dict] = _ytdlp_json,
) -> Optional[PlayResult]:
    """Parse *text* as a play request and resolve it to a watch URL.

    Returns ``None`` when the message is not a play request, so callers can
    fall through to the normal pipeline untouched.
    """
    request = parse_play_request(text)
    if request is None:
        return None
    result = search_top_video(request.query, runner=runner)
    return PlayResult(
        request=request,
        url=result.url,
        title=result.title,
        duration=result.duration,
        channel=result.channel,
        error=result.error,
    )


def play_instruction(result: PlayResult) -> str:
    """The single action a play request becomes: open this watch URL, once.

    The wording matters: one "open this page in <browser>: <url>" sentence is
    read by the request brief as exactly one app/web action, so the turn asks
    for one browser-open approval and never grows a second part.
    """
    return f"Open this page in {result.request.browser}: {result.url}"
