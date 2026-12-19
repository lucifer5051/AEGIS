"""Round 8B integration coverage for research-to-PDF taint handling.

The test drives the incremental Supervisor and real ToolBroker PDF handler.
Only the external research response is stubbed; no live network is used.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List

from src.manager import StateStore, Supervisor, TaskState
from src.reasoning.base import LocalReasoningProvider
from src.reasoning.models import (
    ReasoningMetrics,
    ReasoningProviderStatus,
    ReasoningRequest,
    ReasoningResponse,
)
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.tools.models import ToolResult
from src.trust import AutonomyTier, build_trust_authority
from src.trust.taint import TAINT_APPROVAL_REASON, TaintTracker

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

SOURCE_URLS = (
    "https://research.example/solar-basics",
    "https://research.example/solar-storage",
    "https://research.example/solar-grid",
)
SOURCE_QUOTE = (
    "Solar energy is radiant energy emitted by the Sun and captured for useful work."
)


class _ScriptedProvider(LocalReasoningProvider):
    """Return deterministic tool calls while retaining the real supervisor path."""

    def __init__(self, responses: List[str]) -> None:
        super().__init__(provider_id="round8b-taint", model_id="round8b-taint")
        self._status = ReasoningProviderStatus.READY
        self._responses = list(responses)
        self._index = 0
        self.requests: List[ReasoningRequest] = []

    def initialize(self) -> bool:
        return True

    def is_ready(self) -> bool:
        return True

    def reason(self, request: ReasoningRequest) -> ReasoningResponse:
        self.requests.append(request)
        response = self._responses[min(self._index, len(self._responses) - 1)]
        self._index += 1
        return ReasoningResponse(content=response, model_id="round8b-taint")

    def unload(self) -> bool:
        return True

    def verify_integrity(self) -> bool:
        return True

    def get_metrics(self) -> ReasoningMetrics:
        return ReasoningMetrics(model_id="round8b-taint")


def _research_output() -> str:
    """An explicitly tainted research result with three cited page extracts."""
    content = "\n".join(
        [
            "--- BEGIN UNTRUSTED EXTERNAL CONTENT ---",
            f"[1] Solar basics <{SOURCE_URLS[0]}>",
            SOURCE_QUOTE,
            "Solar collectors convert incoming sunlight into heat or electricity.",
            f"[2] Solar storage <{SOURCE_URLS[1]}>",
            "Thermal and electrochemical storage can shift solar output across time.",
            f"[3] Solar grid <{SOURCE_URLS[2]}>",
            "Grid integration coordinates variable generation with demand and storage.",
            "--- END UNTRUSTED EXTERNAL CONTENT ---",
        ]
    )
    return json.dumps(
        {"untrusted_data": True, "source": "web_research", "content": content}
    )


def _report_text() -> str:
    """A complete report that deliberately quotes and paraphrases source prose."""
    repeated = (
        "Solar energy is radiant energy emitted by the Sun and captured for useful work. "
        "Photovoltaic systems convert sunlight directly into electrical energy, while "
        "solar thermal systems collect heat for buildings, industry, and power generation. "
        "Storage technologies help align daytime generation with evening demand. "
    )
    return (
        "Overview\n\n"
        + SOURCE_QUOTE
        + "\n\n"
        + repeated * 100
        + "\n\nApplications and Grid Integration\n\n"
        + repeated * 30
        + "\n\nSources\n\n"
        + "\n".join(f"- {url}" for url in SOURCE_URLS)
        + "\n"
    )


def _approval_count(conn: Any) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0])


def test_research_then_pdf_allows_source_derived_body_and_creates_file(
    tmp_path: Path, monkeypatch
) -> None:
    """Research -> quoted/paraphrased PDF body completes with at most one approval."""
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(
        tmp_path / "round8b.db", migrations_dir=MIGRATIONS_DIR
    )
    authority = build_trust_authority(
        conn, autonomy_tier=AutonomyTier.FULL_BOUNDED
    )
    broker = ToolBroker(authority)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)

    provider = _ScriptedProvider(
        [
            json.dumps(
                {"tool": "web_research", "arguments": {"query": "solar energy"}}
            ),
            json.dumps(
                {
                    "tool": "make_pdf",
                    "arguments": {
                        "title": "Solar Energy Research Report",
                        "filename": "solar-energy-research.pdf",
                        "text": _report_text(),
                    },
                }
            ),
            json.dumps({"final": "Created the solar energy research PDF."}),
        ]
    )
    supervisor = Supervisor(
        state_store=store,
        trust_authority=authority,
        tool_broker=broker,
        reasoning_provider=provider,
        model_gateway=None,
        planning_mode="incremental",
    )

    real_invoke = broker.invoke

    def invoke_with_stub_research(tool_name: str, args: dict, *pos: Any, **kw: Any):
        if tool_name == "web_research":
            return ToolResult.success(tool_name, _research_output())
        return real_invoke(tool_name, args, *pos, **kw)

    monkeypatch.setattr(broker, "invoke", invoke_with_stub_research)

    result = supervisor.execute_goal("Research solar energy and make a PDF")

    artifact = sage_home / "artifacts" / "solar-energy-research.pdf"
    assert result.success is True, result.synthesis
    assert result.task_record is not None
    assert result.task_record.state == TaskState.COMPLETED
    assert artifact.is_file()
    assert artifact.read_bytes().startswith(b"%PDF-")
    assert _approval_count(conn) <= 1
    assert SOURCE_QUOTE in _report_text()
    assert all(url in _report_text() for url in SOURCE_URLS)
    conn.close()


def test_research_overlap_in_document_body_is_not_provenance_blocked() -> None:
    """Body text may quote source prose and URLs; sensitive argument values may not."""
    tracker = TaintTracker(user_messages="Research solar energy and make a PDF")
    tracker.record_result("web_research", _research_output())

    body_only = {
        "title": "Solar Energy Research Report",
        "text": _report_text(),
        "filename": "solar-energy-research.pdf",
    }
    needs_approval, reason = tracker.check_tool_call(
        "make_pdf",
        body_only,
        safe_artifact_tools=frozenset({"make_pdf"}),
    )
    assert needs_approval is False, reason


def test_source_copied_url_and_path_are_still_provenance_blocked() -> None:
    """Moving a source URL or path into a sensitive argument still requires approval."""
    source_path = r"C:\research\source.pdf"
    tracker = TaintTracker(user_messages="Research solar energy and make a PDF")
    tracker.record_result(
        "web_research",
        json.dumps(
            {
                "untrusted_data": True,
                "source": "web",
                "content": f"Reference URL {SOURCE_URLS[0]} and local path {source_path}",
            }
        ),
    )

    for key, copied_value in (("url", SOURCE_URLS[0]), ("path", source_path)):
        needs_approval, reason = tracker.check_tool_call(
            "make_pdf",
            {key: copied_value},
            safe_artifact_tools=frozenset({"make_pdf"}),
        )
        assert needs_approval is True, key
        assert TAINT_APPROVAL_REASON in reason
        assert "untrusted content" in reason
