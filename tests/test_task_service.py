"""Round 11 — task service, lanes and live status (offline).

The model lane must run one request at a time (6 GB GPU), a second request
waits in its session queue instead of starting a second model call, and a
cancel reaches the right request even when several are in flight.
"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.runtime import SageApplication
from src.ui.server import create_app

TOKEN = "test-token-tasks"
HEADERS = {"X-SAGE-Token": TOKEN}


class _Chunk:
    def __init__(self, text: str) -> None:
        self.content_delta = text
        self.model_id = "qwen3.5:4b"


class _StubGateway:
    def list_models(self, local_only: bool = False):
        return []

    def generate(self, request):
        return SimpleNamespace(content="not json")

    def generate_stream(self, request):
        yield _Chunk("ok")


class _SlowGateway(_StubGateway):
    """Streams four words, one every 0.4 s, recording overlap."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.starts: list = []
        self.ends: list = []

    def generate_stream(self, request):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.starts.append(time.monotonic())
        try:
            for index in range(4):
                time.sleep(0.4)
                yield _Chunk("word" + (" " if index < 3 else ""))
        finally:
            with self.lock:
                self.active -= 1
                self.ends.append(time.monotonic())


def _wait_for(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture()
def service(tmp_path):
    app = SageApplication(db_path=tmp_path / "tasks.db", model_gateway=_StubGateway())
    app.start()
    try:
        yield app, app.task_service
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


def _done(service, task_id):
    record = service.get(task_id)
    return record is not None and record["state"] in ("done", "failed", "cancelled", "interrupted")


def test_model_lane_runs_one_task_at_a_time(service):
    _, svc = service
    assert svc.lane_limits["model"] == 1
    lock = threading.Lock()
    state = {"active": 0, "max": 0}
    order: list = []

    def runner(label: str):
        def run(ctx):
            with lock:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
                order.append(("start", label))
            time.sleep(0.15)
            with lock:
                state["active"] -= 1
                order.append(("end", label))
            return f"done: {label}"

        return run

    first = svc.submit(source="chat", text="one", runner=runner("one"), session_id="s1", lane="model")["id"]
    second = svc.submit(source="chat", text="two", runner=runner("two"), session_id="s1", lane="model")["id"]
    assert _wait_for(lambda: _done(svc, first) and _done(svc, second))
    assert state["max"] == 1
    assert order == [("start", "one"), ("end", "one"), ("start", "two"), ("end", "two")]
    assert svc.get(first)["result_summary"] == "done: one"


def test_priority_jumps_the_queue_within_a_lane(service):
    _, svc = service
    gate = threading.Event()
    order: list = []

    def blocker(ctx):
        gate.wait(timeout=3)
        return None

    def record(label: str):
        def run(ctx):
            order.append(label)
            return None

        return run

    running = svc.submit(
        source="chat", text="blocker", runner=blocker, session_id="a", lane="model", priority=1
    )["id"]
    normal = svc.submit(
        source="chat", text="normal", runner=record("normal"), session_id="b", lane="model", priority=1
    )["id"]
    high = svc.submit(
        source="chat", text="high", runner=record("high"), session_id="c", lane="model", priority=0
    )["id"]
    gate.set()
    assert _wait_for(lambda: _done(svc, running) and _done(svc, normal) and _done(svc, high))
    assert order == ["high", "normal"]


def test_same_session_request_waits_even_in_a_free_lane(service):
    _, svc = service
    gate = threading.Event()
    order: list = []

    def slow(ctx):
        gate.wait(timeout=3)
        order.append("first")
        return None

    def fast(ctx):
        order.append("second")
        return None

    first = svc.submit(source="chat", text="first", runner=slow, session_id="same", lane="tool")["id"]
    second = svc.submit(source="chat", text="second", runner=fast, session_id="same", lane="tool")["id"]
    time.sleep(0.3)
    assert order == []
    gate.set()
    assert _wait_for(lambda: _done(svc, first) and _done(svc, second))
    assert order == ["first", "second"]


def test_cancel_running_sets_its_event_and_cancel_queued_never_runs(service):
    _, svc = service
    started = threading.Event()
    ran_second = []

    def running(ctx):
        started.set()
        ctx.cancel_event.wait(timeout=3)
        return None

    def never(ctx):
        ran_second.append(True)
        return None

    first = svc.submit(source="chat", text="first", runner=running, session_id="s1", lane="model")["id"]
    second = svc.submit(source="chat", text="second", runner=never, session_id="s2", lane="model")["id"]
    assert started.wait(timeout=3)
    cancelled = svc.cancel(second)
    assert cancelled["state"] == "cancelled"
    svc.cancel(first)
    assert svc.get(first)["state"] == "cancelled"
    time.sleep(0.3)
    assert ran_second == []


def test_restart_marks_in_flight_tasks_interrupted(tmp_path):
    db = tmp_path / "restart.db"
    gateway = _StubGateway()
    app = SageApplication(db_path=db, model_gateway=gateway)
    app.start()
    gate = threading.Event()
    try:
        task_id = app.task_service.submit(
            source="chat",
            text="long job",
            runner=lambda ctx: gate.wait(timeout=1),
            session_id="s1",
            lane="model",
        )["id"]
        assert _wait_for(lambda: app.task_service.get(task_id)["state"] == "running")
        app.task_service.stop()
        assert app.task_service.get(task_id)["state"] == "interrupted"
    finally:
        gate.set()
        app.stop()
        app.connection.close()

    restarted = SageApplication(db_path=db, model_gateway=gateway)
    restarted.start()
    try:
        record = restarted.task_service.get(task_id)
        assert record["state"] == "interrupted"
        restored = restarted.task_service.list(session_id="s1")
        assert [t["id"] for t in restored] == [task_id]
        assert "Traceback" not in json.dumps(record)
    finally:
        restarted.stop()
        restarted.connection.close()


def test_two_chat_requests_one_second_apart_do_not_overlap(tmp_path):
    gateway = _SlowGateway()
    app = SageApplication(db_path=tmp_path / "wire.db", model_gateway=gateway)
    app.start()
    client = TestClient(create_app(app, session_token=TOKEN))
    results: dict = {}
    session_box: dict = {}

    def ask(name: str, delay: float, session_id: str = "") -> None:
        stream: list = []
        time.sleep(delay)
        started = time.monotonic()
        body = {"text": "What is the capital of France?", "agent_id": "friday"}
        session_id = session_id or session_box.get("id", "")
        if session_id:
            body["session_id"] = session_id
        with client.stream("POST", "/api/chat/stream", json=body, headers=HEADERS) as response:
            assert response.status_code == 200
            event = None
            for line in response.iter_lines():
                if line.startswith("event: "):
                    event = line[7:].strip()
                elif line.startswith("data: "):
                    payload = json.loads(line[6:])
                    if event == "session":
                        session_box.setdefault("id", payload["session_id"])
                    stream.append((event, payload, time.monotonic() - started))
        results[name] = stream

    try:
        created = client.post("/api/sessions", json={"agent_id": "friday"}, headers=HEADERS)
        assert created.status_code in (200, 201), created.text
        session_box["id"] = created.json()["session"]["session_id"]
        first = threading.Thread(target=ask, args=("first", 0.0))
        second = threading.Thread(target=ask, args=("second", 1.0))
        first.start()
        second.start()
        first.join(timeout=15)
        second.join(timeout=15)
        assert results.get("first") and results.get("second"), results
        assert gateway.max_active == 1
        assert gateway.starts[1] >= gateway.ends[0]
        for name in ("first", "second"):
            assert any(kind == "done" for kind, _, _ in results[name]), name
            assert any(kind == "task" for kind, _, _ in results[name]), name
        # The second request was queued (not silently dropped, not run at once).
        assert any(
            kind == "task" and payload.get("state") == "queued"
            for kind, payload, _ in results["second"]
        )
        tasks = client.get(
            f"/api/requests?session_id={session_box['id']}", headers=HEADERS
        ).json()["tasks"]
        assert len(tasks) == 2
        assert all(t["state"] == "done" for t in tasks)
        assert tasks[0]["id"] != tasks[1]["id"]
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass
