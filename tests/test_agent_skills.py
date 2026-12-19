"""Tests for open Agent Skills layout and lazy SKILL.md loader (Phase 2)."""

from __future__ import annotations

from pathlib import Path

from src.skills.agent_skills import discover_agent_skills, load_agent_skill

EXPECTED_SKILLS = {
    "make-report-pdf",
    "make-word-doc",
    "make-spreadsheet",
    "summarize-document",
    "research-brief",
    "daily-brief",
    "draft-email-reply",
    "organize-folder",
}


def test_builtin_agent_skills_discovered_with_metadata_only() -> None:
    summaries = discover_agent_skills()
    names = {s.name for s in summaries}
    assert EXPECTED_SKILLS.issubset(names)
    for s in summaries:
        assert s.description
        assert not hasattr(s, "body")


def test_load_agent_skill_contains_required_sections() -> None:
    for name in EXPECTED_SKILLS:
        doc = load_agent_skill(name)
        assert doc is not None, f"missing skill {name}"
        assert "## Tools" in doc.body
        assert "## Risk" in doc.body
        assert "## Verification Check" in doc.body
        assert "## Worked Example" in doc.body


def test_load_agent_skill_missing_returns_none(tmp_path: Path) -> None:
    assert load_agent_skill("does-not-exist", skills_dir=tmp_path) is None
