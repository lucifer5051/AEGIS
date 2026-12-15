"""Chat stream pipeline — SSE behaviour (offline).

Covers what SAGE does with one turn after understanding it:

1. A missing essential detail asks exactly one question and runs nothing.
2. Several parts run in order and each result reaches the reply.
3. An approval stops the turn before the later parts run.
4. The model's structured answer being nonsense falls back to the rules.
5. A model that returns nothing still ends with a plain sentence.
6. One failed part does not cancel the parts after it.

The supervisor and the model gateway are stubs; the rest of the runtime
(registry, approval store, tools) is the real one.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.ui.routes as routes
from src.runtime import SageApplication
from src.ui.server import create_app

TOKEN = "test-token-pipeline"
HEADERS = {"X-SAGE-Token": TOKEN}


class _Chunk:
    def __init__(self, text: str) -> None:
        self.content_delta = text
        self.model_id = "qwen3.5:4b"


class _Gateway:
    """Streams a fixed answer; its structured (JSON) answer is configurable."""

    def __init__(self, answer: str = "SAGE test answer.", structured: str = "not json") -> None:
        self.answer = answer
        self.structured = structured
        self.requests: list = []

    def generate(self, request):
        self.requests.append(request)
        return SimpleNamespace(content=self.structured)

    def generate_stream(self, request):
        self.requests.append(request)
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            yield _Chunk(word + (" " if index < len(words) - 1 else ""))

    def list_models(self, local_only: bool = False):
        return []


class _SilentGateway(_Gateway):
    """Answers with nothing at all."""

    def generate_stream(self, request):
        self.requests.append(request)
        return iter(())


class _Supervisor:
    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.goals: list = []
        self._store = None

    def execute_goal(self, text, actor: str = "", session_id: str = ""):
        self.goals.append(text)
        if not self.results:
            raise AssertionError("the supervisor was asked for a goal nobody planned")
        return self.results.pop(0)


def _result(summary: str, state: str = "DONE", ok: bool = True, task_id: str = "task-1"):
    task = SimpleNamespace(task_id=task_id, state=state, error_summary=None if ok else summary)
    return SimpleNamespace(success=ok, synthesis=summary, task_record=task)


def _read_sse(client, url: str, payload: dict):
    events = []
    with client.stream("POST", url, json=payload, headers=HEADERS) as response:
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


@pytest.fixture()
def sage(tmp_path):
    gateway = _Gateway()
    app = SageApplication(db_path=tmp_path / "pipeline.db", model_gateway=gateway)
    app.start()
    client = TestClient(create_app(app, session_token=TOKEN))
    try:
        yield app, client, gateway
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def _phases(events):
    return [payload.get("phase") for kind, payload in events if kind == "status"]


def test_missing_detail_asks_one_question_and_runs_nothing(sage):
    app, client, gateway = sage
    supervisor = _Supervisor([])
    app._supervisor = supervisor

    events = _read_sse(client, "/api/chat/stream", {"text": "Make it better", "agent_id": "friday"})
    kinds = [kind for kind, _ in events]
    done = next(payload for kind, payload in events if kind == "done")

    assert "brief" in kinds
    assert done.get("question") is True
    assert done["text"].count("?") == 1, done["text"]
    assert "executing" not in _phases(events)
    assert "token" not in kinds
    assert "approval" not in kinds
    assert supervisor.goals == []


def test_parts_run_in_order_and_each_result_is_reported(sage):
    app, client, gateway = sage
    supervisor = _Supervisor([_result("Created notes.txt."), _result("Created plan.md.")])
    app._supervisor = supervisor

    text = "Create notes.txt with the shopping list. Create plan.md with the week plan."
    events = _read_sse(client, "/api/chat/stream", {"text": text, "agent_id": "friday"})
    done = next(payload for kind, payload in events if kind == "done")

    assert len(supervisor.goals) == 2, supervisor.goals
    steps = [
        payload.get("step")
        for kind, payload in events
        if kind == "status" and payload.get("phase") == "executing" and payload.get("step")
    ]
    assert steps[:2] == [1, 2], steps
    assert "Created notes.txt." in done["text"]
    assert "Created plan.md." in done["text"]
    assert done["text"].index("Created notes.txt.") < done["text"].index("Created plan.md.")
    assert done.get("parts") == 2


def test_every_paused_part_gets_its_own_approval(sage, monkeypatch):
    app, client, gateway = sage
    supervisor = _Supervisor(
        [
            _result("Step 1 awaits approval.", state="AWAITING_APPROVAL", task_id="task-1"),
            _result("Step 2 awaits approval.", state="AWAITING_APPROVAL", task_id="task-2"),
        ]
    )
    app._supervisor = supervisor
    monkeypatch.setattr(
        routes,
        "pending_approval_for_task",
        lambda app, task_id: {
            "request_id": f"req-{task_id}",
            "task_id": task_id,
            "action": "file_delete",
            "target": f"{task_id}.txt",
        },
    )

    text = "Create notes.txt with the shopping list. Create plan.md with the week plan."
    events = _read_sse(client, "/api/chat/stream", {"text": text, "agent_id": "friday"})
    kinds = [kind for kind, _ in events]
    done = next(payload for kind, payload in events if kind == "done")

    # A pause on one part no longer cancels the parts after it: each paused part
    # reports its own approval, and the UI gets a card for every one.
    assert len(supervisor.goals) == 2, supervisor.goals
    assert kinds.count("approval") == 2
    assert "waiting_approval" in _phases(events)
    assert [a["request_id"] for a in done["approvals"]] == ["req-task-1", "req-task-2"]
    assert done["approval"]["request_id"] == "req-task-1"
    assert "Waiting for your approval" in done["text"]


def test_nonsense_model_json_falls_back_to_the_rules(sage):
    app, client, gateway = sage
    gateway.structured = "I think the user wants a plan, probably."
    supervisor = _Supervisor([])
    app._supervisor = supervisor

    events = _read_sse(client, "/api/chat/stream", {"text": "Make it better", "agent_id": "friday"})
    kinds = [kind for kind, _ in events]
    brief = next(payload for kind, payload in events if kind == "brief")

    assert gateway.requests, "the refiner was never asked"
    assert "error" not in kinds
    assert brief["parts"] and brief["question"]
    assert supervisor.goals == []


def test_silent_model_ends_with_a_plain_sentence(tmp_path):
    gateway = _SilentGateway()
    app = SageApplication(db_path=tmp_path / "silent.db", model_gateway=gateway)
    app.start()
    client = TestClient(create_app(app, session_token=TOKEN))
    try:
        events = _read_sse(client, "/api/chat/stream", {"text": "Hello SAGE", "agent_id": "friday"})
        kinds = [kind for kind, _ in events]
        done = next(payload for kind, payload in events if kind == "done")

        assert "error" not in kinds
        assert "empty answer" in done["text"]
        assert "Traceback" not in done["text"]
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def test_a_failed_part_does_not_cancel_the_next_one(sage):
    app, client, gateway = sage
    supervisor = _Supervisor([_result("Disk is full.", state="FAILED", ok=False), _result("Created plan.md.")])
    app._supervisor = supervisor

    text = "Create notes.txt with the shopping list. Create plan.md with the week plan."
    events = _read_sse(client, "/api/chat/stream", {"text": text, "agent_id": "friday"})
    done = next(payload for kind, payload in events if kind == "done")

    assert len(supervisor.goals) == 2, supervisor.goals
    assert "Couldn't finish: Disk is full." in done["text"]
    assert "Created plan.md." in done["text"]
