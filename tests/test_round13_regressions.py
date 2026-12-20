"""Round 13 regressions for the three product faults found by the benchmark."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.manager.supervisor import Supervisor
from src.tools.models import ToolResultStatus
from src.tools.web_research import MAX_SOURCES, UNTRUSTED_FOOTER, UNTRUSTED_HEADER
from src.ui.routes import chat_text_with_attachments


class _RecordingTools:
    def __init__(self) -> None:
        self.calls = []

    def list_tools(self):
        return {"web_research": object(), "web_fetch_text": object()}

    def invoke(self, name, args, actor=None, project_id=None):
        self.calls.append((name, dict(args)))
        if name == "web_research":
            if int(args["max_sources"]) > MAX_SOURCES:
                return SimpleNamespace(
                    status=ToolResultStatus.ERROR,
                    output="",
                    error_summary=f"web_research.max_sources must be <= {MAX_SOURCES}",
                )
            body = "\n".join(
                [
                    UNTRUSTED_HEADER,
                    "[1] Water cycle <https://en.wikipedia.org/wiki/Water_cycle>",
                    "The water cycle moves water between the land, ocean and air.",
                    UNTRUSTED_FOOTER,
                ]
            )
            return SimpleNamespace(
                status=ToolResultStatus.SUCCESS, output=body, error_summary=None
            )
        return SimpleNamespace(
            status=ToolResultStatus.ERROR, output="", error_summary="not fetched"
        )


def test_supervisor_research_call_stays_within_web_research_tool_bound():
    tools = _RecordingTools()
    sup = Supervisor.__new__(Supervisor)
    sup._tools = tools
    sup._compose_full_pdf_report("Write a report about the water cycle", "Water cycle", [])
    research_calls = [args for name, args in tools.calls if name == "web_research"]
    assert research_calls, "thin report must trigger automatic research"
    assert research_calls[0]["max_sources"] <= MAX_SOURCES


def test_chat_attachment_is_staged_inside_workspace_and_named_in_prompt(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    source = tmp_path / "outside" / "r13_doc.pdf"
    source.parent.mkdir()
    source.write_bytes(b"%PDF-1.4 sample")

    text = chat_text_with_attachments(
        "Summarise the attached document.", [str(source)], workspace=workspace
    )

    marker = "[Attached file: "
    assert marker in text
    rel = text.split(marker, 1)[1].split("]", 1)[0]
    staged = workspace / rel
    assert rel.startswith("runtime/scratch/attachments/")
    assert staged.is_file()
    assert staged.read_bytes() == source.read_bytes()


def test_chat_attachment_missing_file_is_ignored(tmp_path):
    text = chat_text_with_attachments(
        "Hello", [str(tmp_path / "nope.pdf")], workspace=tmp_path
    )
    assert text == "Hello"
