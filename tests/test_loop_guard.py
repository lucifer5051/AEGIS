"""Tests for Phase 4 small-model reliability helpers."""

from __future__ import annotations

from pathlib import Path

from src.agent.loop_guard import (
    LoopGuard,
    cap_tool_result,
    compact_turns,
    select_tools_for_category,
    should_compact,
    verify_artifact,
)


def test_select_tools_for_category_caps_at_eight() -> None:
    tools = [
        "file_read", "file_write", "file_list", "file_move", "file_copy",
        "file_stat", "file_hash", "file_diff", "file_search", "document.read",
        "make_pdf", "make_docx",
    ]
    selected = select_tools_for_category("files", tools)
    assert len(selected) == 8
    assert all(t in tools for t in selected)


def test_cap_tool_result_persists_full_output_and_returns_handle(tmp_path: Path) -> None:
    big = "x" * 5000
    res = cap_tool_result("document.read", big, cache_dir=tmp_path, max_chars=200)
    assert res["truncated"] is True
    assert res["full_chars"] == 5000
    assert len(res["summary"]) == 200
    assert res["untrusted_data"] is True
    handle = Path(res["handle"])
    assert handle.exists()
    assert handle.read_text(encoding="utf-8") == big


def test_compaction_threshold_and_state_note() -> None:
    assert should_compact(4900, 8192) is False
    assert should_compact(5000, 8192) is True
    note = compact_turns(
        goal="Create Q1 report",
        done=["Read notes"],
        pending=["Generate PDF"],
        facts=["Revenue grew 12%"],
        files=["notes.md"],
    )
    assert set(note.keys()) == {"goal", "done", "pending", "facts", "files"}


def test_loop_guard_catches_reworded_repeat_and_max_steps() -> None:
    guard = LoopGuard(max_steps=3)
    assert guard.check_and_record("research_query", {"query": "the local LLM quantization"})[0] is True
    # Reworded with stopwords / different order -> blocked
    ok, reason = guard.check_and_record("research_query", {"query": "quantization local llm"})
    assert ok is False
    assert "Loop detected" in reason

    assert guard.check_and_record("document.read", {"path": "a.pdf"})[0] is True
    assert guard.check_and_record("make_pdf", {"path": "out.pdf"})[0] is True
    ok, reason = guard.check_and_record("file_list", {"path": "."})
    assert ok is False
    assert "max steps" in reason.lower()

    msg = guard.format_final_message(["Read a.pdf"], ["file_list stopped"])
    assert "Done:" in msg and "Failed:" in msg


def test_verify_artifact_checks_magic_headers(tmp_path: Path) -> None:
    good_pdf = tmp_path / "ok.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\nhello")
    assert verify_artifact(good_pdf)[0] is True

    bad_pdf = tmp_path / "bad.pdf"
    bad_pdf.write_bytes(b"not a pdf")
    assert verify_artifact(bad_pdf)[0] is False

    missing = tmp_path / "missing.docx"
    assert verify_artifact(missing)[0] is False
