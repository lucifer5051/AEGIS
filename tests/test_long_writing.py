"""D2: long writing is generated in sections, saved as a file and opened in Notepad."""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from src.agent.command_router import route_clear_command
from src.agent.long_writing import (
    SECTION_LINES,
    line_count,
    open_goal,
    parse_long_writing_request,
    save_passage,
    write_passage,
)
from src.models.adapters.ollama import OllamaProviderAdapter
from src.models.domain import ModelRequest, TaskCategory


def test_parse_100_line_notepad_request():
    request = parse_long_writing_request("open notepad and write a 100 line passage on tokenization")

    assert request is not None
    assert request.lines == 100
    assert request.topic == "tokenization"
    assert request.open_with == "notepad"


@pytest.mark.parametrize(
    "message",
    [
        "open notepad",
        "what is tokenization?",
        "write three lines about tokenization",
        "write 4 lines about tokenization",
    ],
)
def test_non_long_writing_messages_are_not_captured(message):
    assert parse_long_writing_request(message) is None


def test_parse_strips_open_clause_from_topic():
    request = parse_long_writing_request("write 60 lines about climate change and open it in notepad")

    assert request is not None
    assert request.lines == 60
    assert request.topic == "climate change"
    assert request.open_with == "notepad"


class _CountingGateway:
    def __init__(self, override: int = 0) -> None:
        self.prompts: list[str] = []
        self.override = override

    def generate(self, request: ModelRequest):
        self.prompts.append(request.prompt)
        match = re.search(r"Write (\d+) more lines", request.prompt)
        want = int(match.group(1)) if match else SECTION_LINES
        if self.override:
            want = self.override
        content = "\n".join(f"Line {i} about tokenization." for i in range(want))
        return SimpleNamespace(content=content)


def test_write_passage_writes_sections_until_the_requested_length():
    gateway = _CountingGateway()
    request = parse_long_writing_request("write 45 lines on tokenization")

    seen = []
    result = write_passage(gateway, request, on_section=lambda s, t: seen.append((s, t)) or True)

    assert result.line_count == 45
    assert result.rounds == 3
    assert result.stopped is False
    assert len(gateway.prompts) == 3
    assert seen == [(1, 3), (2, 3), (3, 3)]
    assert "Write 5 more lines" in gateway.prompts[-1]


def test_write_passage_bounds_rounds_and_reports_the_real_count():
    gateway = _CountingGateway(override=1)
    request = parse_long_writing_request("write 100 lines on tokenization")

    result = write_passage(gateway, request)

    assert result.line_count < 100
    assert result.rounds == 7
    assert result.line_count == result.rounds
    assert len(gateway.prompts) == result.rounds


def test_write_passage_stops_when_cancelled():
    gateway = _CountingGateway()
    request = parse_long_writing_request("write 100 lines on tokenization")

    result = write_passage(gateway, request, on_section=lambda s, t: s < 2)

    assert result.stopped is True
    assert result.line_count == SECTION_LINES
    assert result.rounds == 1


def test_save_passage_writes_a_txt_file_and_counts_non_empty_lines(tmp_path):
    path = save_passage("first line\n\nsecond line\nthird line\n", "Tokenization", tmp_path)

    assert path.suffix == ".txt"
    assert path.is_file()
    assert line_count(path) == 3
    assert "second line" in path.read_text(encoding="utf-8")


def test_open_file_goal_routes_to_open_local_file(tmp_path):
    path = save_passage("one\ntwo\n", "tokenization", tmp_path)
    routed = route_clear_command(open_goal(path, "notepad"))

    assert routed is not None and routed.kind == "run"
    assert routed.tool == "windows.open_local_file"
    assert routed.arguments == {"path": str(path), "app": "notepad"}


def _start_stub(handler_cls):
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_ollama_reads_done_reason_and_honours_smaller_planning_limit():
    recorded = []

    class StubHandler(BaseHTTPRequestHandler):
        mode = "length"

        def do_POST(self):
            ln = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            recorded.append((self.path, payload))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if self.path == "/api/show":
                body = {"capabilities": ["completion"]}
            elif StubHandler.mode == "length":
                body = {
                    "message": {"role": "assistant", "content": '{"steps": ['},
                    "done": True,
                    "done_reason": "length",
                }
            else:
                body = {"message": {"role": "assistant", "content": "OK"}, "done": True, "done_reason": "stop"}
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    srv, url = _start_stub(StubHandler)
    try:
        adapter = OllamaProviderAdapter(base_url=url, default_model="qwen3.5:4b")
        truncated = adapter.generate(
            ModelRequest(prompt="Plan", model_id="qwen3.5:4b", task_category=TaskCategory.REASONING)
        )
        assert truncated.finish_reason == "length"

        StubHandler.mode = "stop"
        complete = adapter.generate(
            ModelRequest(prompt="Plan", model_id="qwen3.5:4b", task_category=TaskCategory.REASONING)
        )
        assert complete.finish_reason == "stop"

        adapter.generate(
            ModelRequest(
                prompt="Plan",
                model_id="qwen3.5:4b",
                task_category=TaskCategory.REASONING,
                max_tokens=200,
            )
        )
        chats = [p for path, p in recorded if path == "/api/chat"]
        assert chats[-1]["options"]["num_predict"] == 200
        # A larger planning request stays capped at 512.
        adapter.generate(
            ModelRequest(
                prompt="Plan",
                model_id="qwen3.5:4b",
                task_category=TaskCategory.REASONING,
                max_tokens=1024,
            )
        )
        chats = [p for path, p in recorded if path == "/api/chat"]
        assert chats[-1]["options"]["num_predict"] == 512
    finally:
        srv.shutdown()
        srv.server_close()


class _Gateway:
    def __init__(self, logs: list) -> None:
        self.logs = logs

    def generate(self, request):
        self.logs.append(("generate", type(request).__name__))
        match = re.search(r"Write (\d+) more lines", request.prompt)
        want = int(match.group(1)) if match else SECTION_LINES
        content = "\n".join(f"Tokenization paragraph {i}." for i in range(want))
        return SimpleNamespace(content=content)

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
        task = SimpleNamespace(task_id="task-open", state="COMPLETED", error_summary=None)
        return SimpleNamespace(success=True, synthesis="Opened the file.", task_record=task)


@pytest.fixture()
def long_sage(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from src.runtime import SageApplication
    from src.ui.server import create_app

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("SAGE_WORKSPACE_ROOTS", str(workspace))
    logs: list = []
    app = SageApplication(db_path=tmp_path / "long-route.db", model_gateway=_Gateway(logs))
    app.start()
    client = TestClient(create_app(app, session_token="test-token-long"))
    try:
        yield app, client, workspace, logs
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def _read_sse(client, payload: dict):
    events = []
    with client.stream(
        "POST", "/api/chat/stream", json=payload, headers={"X-SAGE-Token": "test-token-long"}
    ) as response:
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


def test_chat_turn_writes_the_passage_saves_it_and_opens_it_in_notepad(long_sage):
    app, client, workspace, _logs = long_sage
    supervisor = _Supervisor()
    app._supervisor = supervisor

    events = _read_sse(
        client,
        {"text": "open notepad and write a 100 line passage on tokenization", "agent_id": "friday"},
    )
    done = next(payload for kind, payload in events if kind == "done")
    assert "Saved 100 lines" in done["text"]
    assert len(supervisor.goals) == 1
    routed = route_clear_command(supervisor.goals[0])
    assert routed is not None and routed.tool == "windows.open_local_file"
    assert routed.arguments["app"] == "notepad"

    saved = list(workspace.glob("*.txt"))
    assert len(saved) == 1
    assert line_count(saved[0]) == 100
    assert "Tokenization paragraph 0." in saved[0].read_text(encoding="utf-8")
