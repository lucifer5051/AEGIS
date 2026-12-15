"""Owner-approved changes (Prompt 28 Phase 5.2).

SAGE can propose a change to its own configuration or a forged skill; only the
owner can approve it. A proposal is a Markdown file with a JSON sidecar:

    <sage data>/proposals/<id>.md        human-readable, with before/after
    <sage data>/proposals/<id>.json      machine metadata (kind, target, patch)
    <sage data>/proposals/rejected/      rejected proposals
    <sage data>/proposals/applied/       approved ones + guidance

Approving never invents success: a configuration patch that fails validation is
rejected before a file is written, and an approval whose effect needs SAGE to
restart returns the exact steps instead of pretending it is live.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_KINDS = ("config", "skill", "docs")
_KNOWN_CONFIG_SECTIONS = {
    "autonomy_profile",
    "security_policy",
    "execution_profile",
    "personality_config",
}


class ProposalError(ValueError):
    """A proposal is malformed or cannot be applied."""


def proposals_root() -> Path:
    base = os.environ.get("SAGE_HOME")
    root = Path(base) / "data" if base else Path.home() / ".sage"
    return root / "proposals"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class Proposal:
    id: str
    kind: str
    title: str
    created_at: str
    status: str = "pending"
    reason: str = ""
    target: str = ""
    before: str = ""
    after: str = ""
    patch: Dict[str, Any] = field(default_factory=dict)
    source: str = "agent"

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)


_TIER_NAMES = {
    0: ("strict_manual", "tier_0_strict_manual", "0"),
    1: ("safe_bounded", "tier_1_safe_bounded", "1"),
    2: ("supervised", "tier_2_supervised", "2"),
    3: ("full_bounded", "tier_3_full_bounded", "3"),
}


def _coerce_tier(value: Any) -> Any:
    """Accept 2, "2", "SUPERVISED" or "TIER_2_SUPERVISED" for autonomy_profile.tier."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    key = str(value or "").strip().lower()
    for number, names in _TIER_NAMES.items():
        if key in names:
            return number
    return value


def _validate_patch(kind: str, patch: Dict[str, Any]) -> None:
    if kind != "config":
        return
    if not isinstance(patch, dict) or not patch:
        raise ProposalError("a config proposal needs a non-empty patch object")
    unknown = [k for k in patch if k not in _KNOWN_CONFIG_SECTIONS]
    if unknown:
        raise ProposalError(
            f"unknown config section(s): {', '.join(sorted(unknown))}; "
            f"known: {', '.join(sorted(_KNOWN_CONFIG_SECTIONS))}"
        )
    profile_patch = patch.get("autonomy_profile")
    if isinstance(profile_patch, dict) and "tier" in profile_patch:
        patch["autonomy_profile"] = {**profile_patch, "tier": _coerce_tier(profile_patch["tier"])}
    # Validate with the real models so a bad diff is caught before approval.
    from src.config.policy_models import (
        AutonomyProfile,
        ExecutionProfile,
        PersonalityConfig,
        SecurityPolicy,
    )

    models = {
        "autonomy_profile": AutonomyProfile,
        "security_policy": SecurityPolicy,
        "execution_profile": ExecutionProfile,
        "personality_config": PersonalityConfig,
    }
    for section, values in patch.items():
        if not isinstance(values, dict):
            raise ProposalError(f"config section {section} must be an object of field -> value")
        model = models[section]
        known_fields = set(model.model_fields)
        unknown_fields = [f for f in values if f not in known_fields]
        if unknown_fields:
            raise ProposalError(
                f"unknown field(s) in {section}: {', '.join(sorted(unknown_fields))}; "
                f"known: {', '.join(sorted(known_fields))}"
            )
        current = model()
        merged = {**current.model_dump(), **values}
        try:
            model.model_validate(merged)
        except Exception as exc:  # pydantic ValidationError
            raise ProposalError(f"config section {section} is invalid: {exc}") from exc


class ProposalStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else proposals_root()

    # -- create -----------------------------------------------------------
    def create(
        self,
        *,
        kind: str,
        title: str,
        reason: str = "",
        target: str = "",
        before: str = "",
        after: str = "",
        patch: Optional[Dict[str, Any]] = None,
        source: str = "agent",
    ) -> Proposal:
        kind = (kind or "config").strip().lower()
        if kind not in VALID_KINDS:
            raise ProposalError(f"kind must be one of {', '.join(VALID_KINDS)}")
        if not (title or "").strip():
            raise ProposalError("a proposal needs a title")
        patch = patch or {}
        _validate_patch(kind, patch)
        prop = Proposal(
            id=uuid.uuid4().hex[:8],
            kind=kind,
            title=title.strip()[:160],
            created_at=_now(),
            reason=reason.strip()[:2000],
            target=target.strip()[:300],
            before=before,
            after=after,
            patch=patch,
            source=source,
        )
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / f"{prop.id}.json").write_text(
            json.dumps(prop.to_json(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (self.root / f"{prop.id}.md").write_text(self.render_markdown(prop), encoding="utf-8")
        return prop

    def render_markdown(self, prop: Proposal) -> str:
        lines = [
            f"# Proposal {prop.id}: {prop.title}",
            "",
            f"- kind: `{prop.kind}`",
            f"- created: {prop.created_at}",
            f"- status: **{prop.status}**",
            f"- source: {prop.source}",
        ]
        if prop.target:
            lines.append(f"- target: `{prop.target}`")
        if prop.reason:
            lines += ["", "## Why", prop.reason]
        if prop.patch:
            lines += ["", "## Proposed config patch", "```json", json.dumps(prop.patch, indent=2), "```"]
        if prop.before or prop.after:
            lines += [
                "",
                "## Before",
                "```",
                prop.before[:4000],
                "```",
                "",
                "## After",
                "```",
                prop.after[:4000],
                "```",
            ]
        lines += [
            "",
            "## Decision",
            f"Approve: `sage proposals approve {prop.id}`",
            f"Reject:  `sage proposals reject {prop.id}`",
            "",
            "Nothing changes until an approval is recorded.",
        ]
        return "\n".join(lines) + "\n"

    # -- read -------------------------------------------------------------
    def _sidecar(self, proposal_id: str) -> Path:
        safe = re.sub(r"[^0-9a-zA-Z_-]", "", proposal_id or "")
        if not safe:
            raise ProposalError("invalid proposal id")
        path = self.root / f"{safe}.json"
        if not path.exists():
            raise ProposalError(f"no proposal '{safe}'")
        return path

    def get(self, proposal_id: str) -> Proposal:
        data = json.loads(self._sidecar(proposal_id).read_text(encoding="utf-8"))
        return Proposal(**data)

    def list(self, status: Optional[str] = None) -> List[Proposal]:
        if not self.root.exists():
            return []
        out = []
        for path in sorted(self.root.glob("*.json")):
            try:
                prop = Proposal(**json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                continue
            if status and prop.status != status:
                continue
            out.append(prop)
        return sorted(out, key=lambda p: p.created_at, reverse=True)

    # -- decide -----------------------------------------------------------
    def _retire(self, prop: Proposal, bucket: str, note: str) -> None:
        target_dir = self.root / bucket
        target_dir.mkdir(parents=True, exist_ok=True)
        for suffix in (".json", ".md"):
            src = self.root / f"{prop.id}{suffix}"
            if src.exists():
                src.replace(target_dir / src.name)
        (target_dir / f"{prop.id}.decision.txt").write_text(note + "\n", encoding="utf-8")

    def reject(self, proposal_id: str, note: str = "rejected by owner") -> Proposal:
        prop = self.get(proposal_id)
        prop.status = "rejected"
        self._retire(prop, "rejected", note)
        return prop

    def approve(self, proposal_id: str, note: str = "") -> Dict[str, Any]:
        """Record approval. Returns what the owner must run for it to take effect."""
        prop = self.get(proposal_id)
        _validate_patch(prop.kind, prop.patch)
        prop.status = "approved"
        steps: List[str] = []
        if prop.kind == "config":
            steps = [
                "Config proposals are applied on the next SAGE start from sage.yaml:",
                f"  merge this patch into sage.yaml:\n{json.dumps(prop.patch, indent=2)}",
                "then restart SAGE. Until then nothing changes.",
            ]
        elif prop.kind == "skill":
            steps = [
                "Forged skills are installed only through the approval-gated forge step:",
                f"  sage forge-from-task \"{prop.title}\"",
            ]
        else:
            steps = ["Apply the before/after text by hand; this proposal only records the change."]
        detail = note or "approved by owner"
        self._retire(prop, "applied", detail + "\n" + "\n".join(steps))
        return {"proposal": prop, "steps": steps}


def create_proposal(**kwargs: Any) -> Dict[str, Any]:
    helper = ProposalStore()
    prop = helper.create(**kwargs)
    return {"id": prop.id, "title": prop.title, "status": prop.status, "path": str(helper.root / f"{prop.id}.md")}
