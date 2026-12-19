"""Tests for Phase 6 Daily Brief ("What needs me today?")."""

from __future__ import annotations

from src.manager.briefing import DailyDraftSuggestion, build_daily_brief


def test_build_daily_brief_marks_unavailable_sources_honestly() -> None:
    brief = build_daily_brief(recent_downloads=["invoice_q1.pdf"])
    assert brief.sources_checked == ["downloads"]
    assert brief.sources_unavailable == ["mail", "calendar"]
    md = brief.render_markdown()
    assert "invoice_q1.pdf" in md
    assert "Unavailable sources: mail, calendar" in md


def test_build_daily_brief_drafts_never_sent_without_approval() -> None:
    draft = DailyDraftSuggestion(
        recipient="alex@example.com",
        subject="Re: Schedule",
        body="Tuesday at 3pm works.",
        sent=True,
        requires_approval=False,
    )
    brief = build_daily_brief(
        unread_mail=["Alex: Tuesday at 3pm?"],
        events_today=["10:00 Standup"],
        recent_downloads=["notes.docx"],
        suggested_drafts=[draft],
    )
    assert len(brief.suggested_drafts) == 1
    assert brief.suggested_drafts[0].sent is False
    assert brief.suggested_drafts[0].requires_approval is True
    md = brief.render_markdown()
    assert "NOT sent — approval required" in md
    assert "10:00 Standup" in md
