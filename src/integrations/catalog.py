"""Integration catalog: data-driven list of things SAGE can connect to.

Phase 1 (Prompt 28). Pure stdlib. The catalog file is owner-extendable
(config/integrations.json). Rules enforced here:

- Entries may only contain known fields; unknown fields fail validation.
- Statuses are one of IMPLEMENTED_TESTED | IMPLEMENTED_NOT_LIVE | PLANNED
  and are reported honestly (a PLANNED entry means the capability does not
  exist in SAGE yet).
- ``required_env`` holds environment variable NAMES only; the catalog is
  validated to contain no secret-looking VALUES.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "integrations.json"

VALID_STATUSES = ("IMPLEMENTED_TESTED", "IMPLEMENTED_NOT_LIVE", "PLANNED")
VALID_TYPES = ("mcp", "oauth", "qr_pairing", "api_key", "cli")
VALID_FIELDS = frozenset(
    {
        "id",
        "name",
        "enables",
        "type",
        "required_env",
        "setup_steps",
        "verify",
        "risk_notes",
        "status",
        "keywords",
        "_comment",
        "version",
    }
)
VALID_VERIFY_KINDS = ("self_check", "env_only", "none")

# A value in required_env that looks like an actual secret (not a NAME).
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{12,}|ey[JA-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,})"
)


class CatalogValidationError(ValueError):
    """The catalog file is invalid (unknown field, bad status, embedded secret...)."""


@dataclass
class Integration:
    id: str
    name: str
    enables: str
    type: str
    setup_steps: List[str]
    status: str
    required_env: List[str] = field(default_factory=list)
    verify: Dict[str, Any] = field(default_factory=dict)
    risk_notes: str = ""
    keywords: List[str] = field(default_factory=list)

    def is_available(self) -> bool:
        return self.status in ("IMPLEMENTED_TESTED", "IMPLEMENTED_NOT_LIVE")

    def to_row(self) -> Dict[str, str]:
        return {"id": self.id, "name": self.name, "status": self.status, "type": self.type}


def _validate_entry(raw: Any, where: str) -> None:
    if not isinstance(raw, dict):
        raise CatalogValidationError(f"{where}: entry must be an object")
    unknown = sorted(set(raw.keys()) - VALID_FIELDS)
    if unknown:
        raise CatalogValidationError(f"{where}: unknown field(s) {unknown}")
    if raw.get("status") not in VALID_STATUSES:
        raise CatalogValidationError(f"{where}: status must be one of {VALID_STATUSES}")
    if raw.get("type") not in VALID_TYPES:
        raise CatalogValidationError(f"{where}: type must be one of {VALID_TYPES}")
    if not str(raw.get("id", "")).strip() or not str(raw.get("name", "")).strip():
        raise CatalogValidationError(f"{where}: id and name are required")
    for env_name in raw.get("required_env", []) or []:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(env_name)):
            raise CatalogValidationError(
                f"{where}: required_env must contain environment variable NAMES only, got {env_name!r}"
            )
    # Secret VALUES must never appear anywhere in the catalog.
    blob = json.dumps(raw)
    if _SECRET_VALUE_RE.search(blob):
        raise CatalogValidationError(f"{where}: looks like a secret value is embedded; store secrets in env only")
    verify = raw.get("verify", {}) or {}
    if not isinstance(verify, dict) or verify.get("kind") not in VALID_VERIFY_KINDS:
        raise CatalogValidationError(f"{where}: verify.kind must be one of {VALID_VERIFY_KINDS}")


def load_catalog(path: Optional[Path] = None) -> List[Integration]:
    """Load and validate the integration catalog."""
    catalog_path = path or DEFAULT_CATALOG_PATH
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("integrations"), list):
        raise CatalogValidationError(f"{catalog_path}: expected an object with an 'integrations' list")
    items: List[Integration] = []
    seen: set[str] = set()
    for idx, raw in enumerate(data["integrations"]):
        where = f"integrations[{idx}]"
        _validate_entry(raw, where)
        iid = str(raw["id"])
        if iid in seen:
            raise CatalogValidationError(f"{where}: duplicate id {iid!r}")
        seen.add(iid)
        items.append(
            Integration(
                id=iid,
                name=str(raw["name"]),
                enables=str(raw.get("enables", "")),
                type=str(raw["type"]),
                setup_steps=[str(s) for s in raw.get("setup_steps", [])],
                status=str(raw["status"]),
                required_env=[str(e) for e in raw.get("required_env", [])],
                verify=dict(raw.get("verify", {}) or {}),
                risk_notes=str(raw.get("risk_notes", "")),
                keywords=[str(k).lower() for k in raw.get("keywords", [])],
            )
        )
    return items


def find_integration(catalog: List[Integration], integration_id: str) -> Optional[Integration]:
    iid = integration_id.strip().lower()
    for item in catalog:
        if item.id == iid:
            return item
    return None


_KEYWORDS_BY_ID = {
    "whatsapp": ["whatsapp", "wa chat", "owner chat"],
    "email-smtp": ["email", "e-mail", "mail", "smtp", "send mail"],
    "telegram": ["telegram", "bot"],
    "google-workspace": ["google", "gmail", "calendar", "drive", "docs"],
    "notion": ["notion"],
    "github": ["github", "git hub", "pull request", "issue"],
    "demo-mcp": ["demo", "mcp demo"],
    "windows-mcp": ["windows-mcp", "windows mcp"],
    "filesystem-mcp": ["filesystem mcp", "file mcp"],
    "blender-mcp": ["blender", "3d"],
    "local-documents": ["pdf", "docx", "xlsx", "spreadsheet", "document", "csv", "markdown"],
}


def match_integrations_for_task(catalog: List[Integration], task_text: str) -> List[Integration]:
    """Best-effort keyword match between a task description and catalog entries."""
    text = (task_text or "").lower()
    matches: List[Integration] = []
    for item in catalog:
        kws = item.keywords or _KEYWORDS_BY_ID.get(item.id, [])
        if any(kw in text for kw in kws):
            matches.append(item)
    return matches


def format_table(catalog: List[Integration]) -> str:
    """Plain table: id, status, enabled."""
    headers = ("id", "status", "enabled")
    rows = [
        (item.id, item.status, "yes" if item.is_available() else "no (planned)")
        for item in catalog
    ]
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    out = [line, "-" * len(line)]
    out.extend("  ".join(c.ljust(w) for c, w in zip(row, widths)) for row in rows)
    return "\n".join(out)
