"""D3: "now give this in word doc" builds a real document from the previous answer."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agent import document_request as docs
from src.agent.command_router import route_clear_command
from src.agent.document_request import goal_for, parse_document_goal, resolve_document_request
from src.manager.models import StepState, TaskState
from src.manager.state_store import StateStore
from src.manager.supervisor import Supervisor
from src.runtime import SageApplication
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.tools.documents import verify_docx
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

PARAGRAPH = (
    "Tokenization breaks text into smaller pieces called tokens. "
    "Search engines and language models both depend on it."
)


def test_this_word_doc_builds_a_docx_command_from_the_previous_answer():
    request = resolve_document_request("now give this in word doc", PARAGRAPH)

    assert request is not None and request.ok
    assert request.tool == "make_docx"
    assert request.arguments["path"].endswith(".docx")
    document = json.loads(request.arguments["document_json"])
    assert document["sections"][0]["paragraphs"] == [PARAGRAPH]


def test_without_a_previous_answer_it_asks_what_to_put_in_the_document():
    request = resolve_document_request("now give this in word doc", "")

    assert request is not None
    assert not request.ok and request.needs_source
    assert "What should I put in the Word document?" in request.question


@pytest.mark.parametrize(
    ("phrase", "tool", "suffix"),
    [
        ("give this as a pdf", "make_pdf", ".pdf"),
        ("put that in excel", "make_xlsx", ".xlsx"),
        ("save it as csv", "make_csv", ".csv"),
        ("give this in markdown", "make_markdown", ".md"),
    ],
)
def test_pdf_excel_csv_and_markdown_resolve_to_their_registered_tools(phrase, tool, suffix):
    from src.tools.documents import validate_document

    request = resolve_document_request(phrase, PARAGRAPH)

    assert request is not None and request.ok
    assert request.tool == tool
    assert request.arguments["path"].endswith(suffix)
    validate_document(json.loads(request.arguments["document_json"]))


def test_concise_followup_now_it_in_word_routes_to_docx_with_generated_path():
    request = resolve_document_request("now it in word", PARAGRAPH)

    assert request is not None and request.ok
    assert request.tool == "make_docx"
    assert request.arguments["path"].endswith(".docx")
    assert Path(request.arguments["path"]).name


def test_explicit_document_requests_without_a_back_reference_are_left_to_the_planner():
    assert resolve_document_request("make a word doc about tokenization", PARAGRAPH) is None
    assert resolve_document_request("what is a word document?", PARAGRAPH) is None


def test_routed_document_goal_becomes_a_clear_run_command_with_document_json():
    request = resolve_document_request("give this in word doc", PARAGRAPH)
    goal = goal_for(request)

    assert parse_document_goal(goal) is not None
    routed = route_clear_command(goal)
    assert routed is not None and routed.kind == "run"
    assert routed.tool == "make_docx"
    assert json.loads(routed.arguments["document_json"])["sections"][0]["paragraphs"] == [PARAGRAPH]


def test_previous_answer_reads_only_assistant_messages():
    history = [
        SimpleNamespace(role="user", content="write a paragraph on tokenization"),
        SimpleNamespace(role="agent", content=PARAGRAPH),
        SimpleNamespace(role="user", content="now give this in word doc"),
    ]
    assert docs.previous_answer(history) == PARAGRAPH
    assert docs.previous_answer([SimpleNamespace(role="user", content="hi")]) == ""


class _StubProvider:
    """Would ask to write a sentinel file if the planner were consulted."""

    def __init__(self, sentinel: Path) -> None:
        self.sentinel = sentinel

    def is_ready(self) -> bool:
        return True

    def reason(self, request):  # pragma: no cover - must never be called
        raise AssertionError("the document goal must route deterministically, not through the model")


def test_routed_word_doc_goes_through_approval_and_verify_docx(tmp_path, monkeypatch):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(tmp_path / "doc.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    ta._policy.set_autonomy_tier(AutonomyTier.SAFE_BOUNDED)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    sup = Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        reasoning_provider=_StubProvider(workspace / "planner-was-used.txt"),
        planning_mode="incremental",
    )

    request = resolve_document_request("now give this in word doc", PARAGRAPH)
    result = sup.execute_goal(goal_for(request), actor="owner")

    paused = result.task_record
    assert paused is not None
    assert paused.state == TaskState.AWAITING_APPROVAL
    steps = store.list_task_steps(paused.task_id)
    assert steps[0].tool_name == "make_docx"
    assert steps[0].state == StepState.AWAITING_APPROVAL

    sup.approve_step(paused.task_id, steps[0].step_id, actor="owner")
    resumed = sup.resume_task(paused.task_id, actor="owner")
    assert resumed.state == TaskState.COMPLETED

    created = list(sage_home.rglob("*.docx")) + list(workspace.rglob("*.docx"))
    assert created, "make_docx did not write a file"
    verify_docx(created[0])
    from docx import Document

    text = "\n".join(p.text for p in Document(str(created[0])).paragraphs)
    assert PARAGRAPH in text


class _Gateway:
    def generate(self, request):
        return SimpleNamespace(content="not json")

    def generate_stream(self, request):
        yield SimpleNamespace(content="Done.")

    def list_models(self, local_only: bool = False):
        return []


class _Supervisor:
    def __init__(self) -> None:
        self.goals: list = []
        self._store = None

    def execute_goal(self, text, actor: str = "", session_id: str = ""):
        self.goals.append(text)
        task = SimpleNamespace(task_id="task-doc", state="DONE", error_summary=None)
        return SimpleNamespace(success=True, synthesis="Created the document.", task_record=task)


@pytest.fixture()
def doc_sage(tmp_path):
    from fastapi.testclient import TestClient

    from src.ui.server import create_app

    app = SageApplication(db_path=tmp_path / "doc-route.db", model_gateway=_Gateway())
    app.start()
    client = TestClient(create_app(app, session_token="test-token-doc"))
    try:
        yield app, client
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def _read_sse(client, payload: dict):
    events = []
    with client.stream("POST", "/api/chat/stream", json=payload, headers={"X-SAGE-Token": "test-token-doc"}) as response:
        assert response.status_code == 200
        event = None
        for line in response.iter_lines():
            if not line:
                continue
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
    return events


def test_chat_turn_routes_give_this_in_word_doc_to_make_docx(doc_sage):
    app, client = doc_sage
    events = _read_sse(client, {"text": "write a paragraph on tokenization", "agent_id": "friday"})
    session_id = next(payload for kind, payload in events if kind == "session")["session_id"]

    registry = app.agent_registry
    registry.record_message(session_id, role="agent", content=PARAGRAPH, model_name="sage")

    supervisor = _Supervisor()
    app._supervisor = supervisor
    events = _read_sse(
        client,
        {"text": "now give this in word doc", "agent_id": "friday", "session_id": session_id},
    )
    done = next(payload for kind, payload in events if kind == "done")
    assert done.get("question") is not True
    assert len(supervisor.goals) == 1
    assert supervisor.goals[0].startswith("Give this text in Word document (.docx):")
    assert PARAGRAPH in supervisor.goals[0]
    routed = route_clear_command(supervisor.goals[0])
    assert routed is not None and routed.tool == "make_docx"


def test_chat_turn_without_a_previous_answer_asks_what_to_put_in_it(doc_sage):
    app, client = doc_sage
    app._supervisor = _Supervisor()
    events = _read_sse(client, {"text": "now give this in word doc", "agent_id": "friday"})
    token = next(payload for kind, payload in events if kind == "token")
    assert "What should I put in the Word document?" in token["text"]
