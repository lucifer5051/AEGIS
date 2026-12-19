"""Open Agent Skills loader (folder + SKILL.md with lazy body loading).

Loads only ``name`` and ``description`` from YAML frontmatter into context
until a skill is explicitly requested, keeping small-model prompts lean.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from src.storage.paths import get_repo_root


@dataclass(frozen=True)
class SkillSummary:
    """Metadata always safe to place in model context."""

    name: str
    description: str
    path: Path


@dataclass(frozen=True)
class SkillDocument:
    """Full skill loaded lazily when selected."""

    name: str
    description: str
    body: str
    path: Path


def _parse_frontmatter(text: str) -> tuple[Dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    raw_meta = yaml.safe_load(parts[1]) or {}
    if not isinstance(raw_meta, dict):
        return {}, parts[2].strip()
    meta = {str(k): str(v) for k, v in raw_meta.items() if v is not None}
    return meta, parts[2].strip()


def discover_agent_skills(skills_dir: Optional[Path] = None) -> List[SkillSummary]:
    """Return lightweight (name, description) summaries for every valid SKILL.md."""
    root = Path(skills_dir) if skills_dir is not None else (get_repo_root() / "skills")
    if not root.exists():
        return []
    summaries: List[SkillSummary] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        meta, _ = _parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
        name = meta.get("name", "").strip()
        desc = meta.get("description", "").strip()
        if not name or not desc:
            continue
        summaries.append(SkillSummary(name=name, description=desc, path=skill_md.resolve()))
    return summaries


def load_agent_skill(name: str, skills_dir: Optional[Path] = None) -> Optional[SkillDocument]:
    """Load the full SKILL.md body lazily for a single skill by name."""
    target = str(name or "").strip().lower()
    if not target:
        return None
    for summary in discover_agent_skills(skills_dir=skills_dir):
        if summary.name.lower() == target:
            meta, body = _parse_frontmatter(summary.path.read_text(encoding="utf-8"))
            return SkillDocument(
                name=meta.get("name", summary.name),
                description=meta.get("description", summary.description),
                body=body,
                path=summary.path,
            )
    return None
