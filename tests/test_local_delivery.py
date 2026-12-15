"""A document asked for "here in chat" is created and offered as a download card.

The turn must not be read as an outward send (no recipient), must not answer a
vagueness question it can already satisfy, and the card must come from the file
the tool actually wrote.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.agent.request_brief import PartCategory, build_brief, classify_part
from src.ui.routes import _generated_files, format_task_summary


def _brief(text: str):
    return build_brief(text, allow_model=False)


def test_make_a_document_is_a_creation_not_a_question():
    part = classify_part("make a document")
    assert part.category is PartCategory.CREATE
    assert part.missing == ()


def test_make_a_pdf_and_plan_are_creations():
    for text in ("make a pdf", "make a plan", "make a file", "make me a document"):
        part = classify_part(text)
        assert part.category is PartCategory.CREATE, text
        assert part.missing == (), text


def test_vague_creation_requests_still_ask():
    for text in ("make it better", "make it work", "make something"):
        brief = _brief(text)
        assert brief.question, text


def test_document_sent_here_in_chat_needs_no_recipient():
    brief = _brief("make a document and send it to me here in chat")
    assert brief.question is None
    categories = [p.category for p in brief.parts]
    assert categories == [PartCategory.CREATE, PartCategory.CREATE]
    for part in brief.parts:
        assert "who or where to send it" not in part.missing
        assert "what you want done" not in part.missing


def test_sending_to_a_person_stays_an_outward_send():
    part = classify_part("send this to Priya")
    assert part.category is PartCategory.EXTERNAL
    assert part.risk == "approval"


def test_outward_send_without_a_recipient_still_asks():
    part = classify_part("send the report")
    assert part.category is PartCategory.EXTERNAL
    assert "who or where to send it" in part.missing


def _obs(tool: str, output, exit_code: int = 0):
    return SimpleNamespace(tool_name=tool, raw_output=json.dumps(output), exit_code=exit_code)


def test_generated_files_come_from_generate_file_output():
    result = SimpleNamespace(
        observations=[
            _obs(
                "generate_file",
                {
                    "name": "brief.docx",
                    "path": "C:/work/brief.docx",
                    "type": "docx",
                    "size_bytes": 2048,
                    "verified": True,
                    "download_url": "/api/artifacts/download?name=brief.docx",
                },
            ),
            _obs("file_write", {"name": "notes.md"}, 0),
            _obs("generate_file", {"name": "broken.pdf"}, 1),
        ]
    )
    files = _generated_files(result)
    assert [f["name"] for f in files] == ["brief.docx"]
    assert files[0]["download_url"].endswith("brief.docx")
    assert "internal" not in files[0]


def test_summary_carries_a_download_card_per_written_file():
    detail = {
        "ok": True,
        "synthesis": "Created the document.",
        "files": [{"name": "brief.docx", "type": "docx", "size_bytes": 2048}],
    }
    summary = format_task_summary(detail)
    assert "Created the document." in summary
    body = summary.split("```generate-file\n", 1)[1].split("```", 1)[0]
    parsed = json.loads(body)
    assert [f["name"] for f in parsed["files"]] == ["brief.docx"]


def test_summary_without_a_written_file_has_no_card():
    summary = format_task_summary({"ok": True, "synthesis": "Opened the page."})
    assert "generate-file" not in summary
    assert summary == "Opened the page."
