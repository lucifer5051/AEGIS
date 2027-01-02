"""Read-only Google Workspace connector (workspace-mcp, --read-only).

Request detection, read plans and connection state are deterministic: the
reply is composed from tool output in code, so mail and document text never
reaches any model (local or remote fallback). Mail/document text stays
untrusted via TaintTracker in the route.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: Search/list tool per service (the first step of every plan).
SEARCH_TOOLS: Dict[str, str] = {
    "gmail": "search_gmail_messages",
    "calendar": "get_events",
    "drive": "search_drive_files",
    "docs": "search_drive_files",
    "sheets": "search_drive_files",
}

#: Read tool per service (follows the search, at most MAX_ITEMS_PER_SERVICE).
READ_TOOLS: Dict[str, str] = {
    "gmail": "get_gmail_message_content",
    "calendar": "get_events",
    "drive": "get_drive_file_content",
    "docs": "get_doc_content",
    "sheets": "read_sheet_values",
}

#: Every read-only tool SAGE may allow. Nothing that sends, deletes, shares
#: or edits is ever in tools_allow.
READ_ONLY_TOOLS: Tuple[str, ...] = tuple(
    dict.fromkeys(list(SEARCH_TOOLS.values()) + list(READ_TOOLS.values()))
)

#: Write/side-effect tool names that must never be whitelisted.
FORBIDDEN_TOOLS: Tuple[str, ...] = (
    "send_gmail_message",
    "create_gmail_draft",
    "delete_gmail_message",
    "modify_gmail_message",
    "create_event",
    "update_event",
    "delete_event",
    "upload_drive_file",
    "share_drive_file",
    "delete_drive_file",
    "create_doc",
    "update_doc_content",
    "create_sheet",
    "update_sheet_values",
)

USER_CONFIG_PATH = Path.home() / ".aegis" / "mcp_servers.json"
SERVER_NAME = "google_workspace"
MAX_ITEMS_PER_SERVICE = 3

#: Read-only tools exposed by workspace-mcp 2.12 for the five enabled services.
CONNECTOR_TOOLS: Tuple[str, ...] = (
    "search_gmail_messages",
    "get_gmail_message_content",
    "get_gmail_messages_content_batch",
    "get_gmail_thread_content",
    "list_gmail_labels",
    "list_calendars",
    "get_events",
    "query_freebusy",
    "search_drive_files",
    "get_drive_file_content",
    "list_drive_items",
    "search_docs",
    "get_doc_content",
    "get_doc_as_markdown",
    "list_spreadsheets",
    "get_spreadsheet_info",
    "read_sheet_values",
)

#: The exact stdio server config SAGE writes into %USERPROFILE%\.aegis.
_CONNECTOR_ENTRY: Dict[str, Any] = {
    "name": SERVER_NAME,
    "command": "uvx",
    "args": ["workspace-mcp", "--read-only", "--tools", "gmail", "calendar", "drive", "docs", "sheets"],
    "env_allow": [
        "GOOGLE_OAUTH_CLIENT_ID",
        "GOOGLE_OAUTH_CLIENT_SECRET",
        "USER_GOOGLE_EMAIL",
        "GOOGLE_CLIENT_SECRET_PATH",
    ],
    "enabled": True,
    "tools_allow": list(CONNECTOR_TOOLS),
    "tools_deny": list(FORBIDDEN_TOOLS),
    "risk_overrides": {tool: "LOW" for tool in CONNECTOR_TOOLS},
    "description": (
        "workspace-mcp (MIT) for Gmail, Calendar, Drive, Docs, Sheets. "
        "Read-only (--read-only); cannot send, delete, share or edit."
    ),
}

SERVICE_LABELS: Dict[str, str] = {
    "gmail": "Gmail",
    "calendar": "Calendar",
    "drive": "Drive",
    "docs": "Docs",
    "sheets": "Sheets",
}


@dataclass(frozen=True)
class GoogleWorkspaceRequest:
    service: str
    query: str = ""

    @property
    def label(self) -> str:
        return SERVICE_LABELS[self.service]


@dataclass(frozen=True)
class ToolStep:
    tool: str
    args: Dict[str, Any]


_GMAIL = re.compile(r"\b(gmail|mails?|inbox|e-?mails?|unread)\b", re.IGNORECASE)
_CALENDAR = re.compile(r"\b(calendar|calender|events?|meetings?|schedule|agenda)\b", re.IGNORECASE)
_DRIVE = re.compile(r"\b(drive|files? (in|on) (my )?drive)\b", re.IGNORECASE)
_DOCS = re.compile(r"\b(docs?|documents?)\b", re.IGNORECASE)
_SHEETS = re.compile(r"\b(sheets?|spreadsheets?)\b", re.IGNORECASE)


def detect_google_workspace_request(text: str) -> Optional[GoogleWorkspaceRequest]:
    """Return the service asked about, or None when this is ordinary chat."""
    low = str(text or "").lower()
    if not low:
        return None
    # "Word/Excel" are document-format requests, not Google services.
    if re.search(r"\b(word|excel|powerpoint|notepad|word doc|docx|xlsx)\b", low):
        return None
    # A bare product mention ("my google doc") is not a question by itself.
    if not re.search(r"(what|which|when|show|list|find|read|open|tell|check|any|see|get|search|summar|new|latest|today|tomorrow|upcoming|recent|my|unread)", low):
        return None
    if _GMAIL.search(low):
        query = "is:unread newer_than:2d" if re.search(r"new|unread|latest|recent", low) else "in:inbox newer_than:7d"
        return GoogleWorkspaceRequest("gmail", query)
    if _SHEETS.search(low):
        return GoogleWorkspaceRequest("sheets", "")
    if _DOCS.search(low):
        return GoogleWorkspaceRequest("docs", "")
    if _CALENDAR.search(low):
        return GoogleWorkspaceRequest("calendar", "")
    if _DRIVE.search(low):
        return GoogleWorkspaceRequest("drive", "")
    return None


_ID_TOKEN = r"[A-Za-z0-9_-]{10,}"


def _extract_ids(raw: str) -> List[str]:
    """Pull item ids out of a search result (JSON first, then free text)."""
    text = str(raw or "")
    ids: List[str] = []
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("items", "results", "events", "messages", "files", "value"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    for key in ("id", "message_id", "file_id", "event_id", "document_id", "spreadsheet_id"):
                        val = item.get(key)
                        if isinstance(val, str) and re.fullmatch(_ID_TOKEN, val):
                            ids.append(val)
                            break
    except Exception:
        pass
    if not ids:
        seen = set()
        for match in re.finditer(rf"\bid[\"']?\s*[:=]\s*[\"']?({_ID_TOKEN})", text, re.IGNORECASE):
            if match.group(1) not in seen:
                seen.add(match.group(1))
                ids.append(match.group(1))
    return ids[:MAX_ITEMS_PER_SERVICE]


def plan_google_workspace_steps(
    request: GoogleWorkspaceRequest,
    search_output: str,
    *,
    now: Optional[datetime] = None,
) -> List[ToolStep]:
    """Search first, then read at most MAX_ITEMS_PER_SERVICE found items."""
    now = now or datetime.now(timezone.utc)
    steps: List[ToolStep] = []
    if request.service == "calendar":
        steps.append(
            ToolStep(
                READ_TOOLS["calendar"],
                {
                    "calendar_id": "primary",
                    "time_min": now.isoformat(),
                    "time_max": (now + timedelta(days=7)).isoformat(),
                },
            )
        )
        return steps
    if request.service == "gmail":
        for message_id in _extract_ids(search_output):
            steps.append(ToolStep(READ_TOOLS["gmail"], {"message_id": message_id}))
        return steps
    read_tool = READ_TOOLS[request.service]
    for file_id in _extract_ids(search_output):
        if read_tool == "get_drive_file_content":
            steps.append(ToolStep(read_tool, {"file_id": file_id}))
        elif read_tool == "get_doc_content":
            steps.append(ToolStep(read_tool, {"document_id": file_id}))
        else:
            steps.append(ToolStep(read_tool, {"spreadsheet_id": file_id}))
    return steps


def _clean_lines(raw: str, limit: int = MAX_ITEMS_PER_SERVICE * 2) -> List[str]:
    out: List[str] = []
    for line in str(raw or "").splitlines():
        line = line.strip().lstrip("-*•0123456789. ")
        if line and not line.startswith(("Auth", "Error", "**")):
            out.append(line[:200])
        if len(out) >= limit:
            break
    return out


def summarize_results(
    request: GoogleWorkspaceRequest,
    search_output: str,
    read_outputs: List[str],
) -> str:
    """Human reply that names the service and how many items were read."""
    read_count = len(read_outputs)
    if read_count == 0 and not str(search_output or "").strip():
        return (
            f"{request.label} returned nothing readable. "
            "If Google sign-in has not happened yet, open Settings → Connections → Google Workspace and press Connect."
        )
    lines = _clean_lines(search_output)
    parts: List[str] = [f"{request.label} — read {read_count} item{'s' if read_count != 1 else ''}."]
    if lines:
        parts.append("")
        parts.extend(f"- {line}" for line in lines[:MAX_ITEMS_PER_SERVICE])
    if read_count:
        parts.append("")
        for output in read_outputs:
            body = _clean_lines(output, limit=6)
            if body:
                parts.extend(f"  {line}" for line in body)
    return "\n".join(parts).strip()


def not_connected_reply(request: GoogleWorkspaceRequest) -> str:
    return (
        f"{request.label} is not connected yet. "
        "Open Settings → Connections → Google Workspace and press Connect, then ask again."
    )


# --------------------------------------------------------------------------
# Connection state (settings card)
# --------------------------------------------------------------------------

CREDENTIALS_DIR_ENV = "GOOGLE_MCP_CREDENTIALS_DIR"
PROOF_PATH_ENV = "SAGE_GOOGLE_WORKSPACE_STATE_PATH"
DEFAULT_CREDENTIALS_DIR = Path.home() / ".google_workspace_mcp" / "credentials"


def credentials_dir(env: Optional[Dict[str, str]] = None) -> Path:
    env = env if env is not None else dict(os.environ)
    custom = str(env.get(CREDENTIALS_DIR_ENV, "") or "").strip()
    return Path(custom) if custom else DEFAULT_CREDENTIALS_DIR


def load_user_config(path: Optional[Path] = None) -> Dict[str, Any]:
    path = path or USER_CONFIG_PATH
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("servers"), list):
            return raw
    except Exception:
        pass
    return {"servers": []}


def save_user_config(data: Dict[str, Any], path: Optional[Path] = None) -> None:
    path = path or USER_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _find_server(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for entry in data.get("servers", []):
        if isinstance(entry, dict) and entry.get("name") == SERVER_NAME:
            return entry
    return None


def enable_connector(path: Optional[Path] = None) -> bool:
    """Enable google_workspace in the user config, keeping every other entry."""
    path = path or USER_CONFIG_PATH
    data = load_user_config(path)
    entry = _find_server(data)
    if entry is None:
        data.setdefault("servers", []).append(copy.deepcopy(_CONNECTOR_ENTRY))
    else:
        for key, value in _CONNECTOR_ENTRY.items():
            if key != "name":
                entry.setdefault(key, copy.deepcopy(value))
        entry["enabled"] = True
    save_user_config(data, path)
    return True


def disable_connector(path: Optional[Path] = None) -> bool:
    path = path or USER_CONFIG_PATH
    data = load_user_config(path)
    entry = _find_server(data)
    if entry is None:
        return False
    entry["enabled"] = False
    save_user_config(data, path)
    return True


def _token_expiry(raw: str) -> Optional[datetime]:
    try:
        expiry = json.loads(raw).get("expiry")
    except Exception:
        return None
    if not expiry:
        return None
    try:
        parsed = datetime.fromisoformat(str(expiry))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def connector_state(
    *,
    config_path: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> str:
    """One of: not_set_up, sign_in_needed, connected, expired."""
    now = now or datetime.now(timezone.utc)
    data = load_user_config(config_path)
    entry = _find_server(data)
    if entry is None or not entry.get("enabled"):
        return "not_set_up"
    directory = credentials_dir(env)
    tokens: List[Path] = []
    if directory.is_dir():
        tokens = [p for p in directory.glob("*.json") if p.is_file()]
    if not tokens:
        return "sign_in_needed"
    states: List[str] = []
    for token in tokens:
        raw = token.read_text(encoding="utf-8", errors="ignore")
        try:
            payload = json.loads(raw)
        except Exception:
            states.append("expired")
            continue
        if not isinstance(payload, dict):
            states.append("expired")
            continue
        expiry = _token_expiry(raw)
        has_refresh = bool(payload.get("refresh_token"))
        if has_refresh:
            states.append("connected")
        elif expiry is None:
            states.append("connected")
        elif expiry <= now:
            states.append("expired")
        else:
            states.append("connected")
    if "expired" in states and "connected" not in states:
        return "expired"
    # A stored token alone is not a proven connection: the settings card may
    # show Connected only after a harmless read succeeded for this account.
    from src.agent import google_signin as gs
    proof_path = str((env or {}).get(PROOF_PATH_ENV, "") or "").strip()
    proof = gs.read_proof(Path(proof_path) if proof_path else None)
    if not proof or proof.get("state") != "connected":
        return "sign_in_needed"
    proof_email = str(proof.get("email") or "").strip().lower()
    token_emails = {gs.token_email_for(path) for path in tokens} - {""}
    if proof_email and token_emails and proof_email not in token_emails:
        return "sign_in_needed"
    return "connected"


STATE_LABELS: Dict[str, str] = {
    "not_set_up": "Not set up",
    "sign_in_needed": "Ready to connect",
    "waiting_for_sign_in": "Waiting for sign-in",
    "connected": "Connected",
    "expired": "Expired",
    "error": "Error",
}
