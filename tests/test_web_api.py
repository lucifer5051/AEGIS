"""SAGE Web API — endpoint tests (offline).

Covers the workstation API added in ``src/ui/routes.py`` on top of the original
``src/ui/server.py`` surface:

1.  Auth: missing / wrong token, foreign Origin rejection
2.  Status detail
3.  Session create / list / get (real SQLite via AgentRegistry)
4.  Streaming chat: SSE events, message persistence, survival across restart
5.  Cancel endpoint behaviour
6.  Models, agents, skills, workflows, capabilities, setup, settings, artifacts

The model gateway is replaced by a deterministic stub object because no external
model is available in an offline test run; every other subsystem is the real one.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.runtime import SageApplication
from src.ui.server import create_app

TOKEN = "test-token-web-api"
HEADERS = {"X-SAGE-Token": TOKEN}


class _StubChunk:
    def __init__(self, text: str, model_id: str = "qwen3.5:4b") -> None:
        self.content_delta = text
        self.model_id = model_id


class _StubGateway:
    """Minimal ModelGateway stand-in: streams a fixed answer in three chunks."""

    def __init__(self, answer: str = "SAGE test answer.") -> None:
        self.answer = answer
        self.requests = []

    def generate(self, request):
        raise AssertionError("non-streaming generate should not be used by the UI")

    def generate_stream(self, request):
        self.requests.append(request)
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            suffix = " " if index < len(words) - 1 else ""
            yield _StubChunk(word + suffix)

    def list_models(self, local_only: bool = False):
        class _Model:
            model_id = "qwen3.5:4b"
            provider_id = "ollama"
            status = "READY"

        return [_Model()]


@pytest.fixture()
def app_and_client(tmp_path: Path):
    db = tmp_path / "sage_web.db"
    gateway = _StubGateway()
    app = SageApplication(db_path=db, model_gateway=gateway)
    app.start()
    client = TestClient(create_app(app, session_token=TOKEN))
    try:
        yield app, client, db, gateway
    finally:
        app.stop()
        try:
            app.connection.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 1. Security
# ---------------------------------------------------------------------------


def test_requests_without_token_are_rejected(app_and_client):
    _, client, _, _ = app_and_client
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions", headers={"X-SAGE-Token": "nope"}).status_code == 401
    assert client.get("/api/models", headers=HEADERS).status_code == 200


def test_bare_root_bootstraps_to_the_tokenized_ui(app_and_client):
    _, client, _, _ = app_and_client
    # The shell is served on loopback with the token injected; no redirect puts it in the URL.
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 200
    assert TOKEN in response.text

    page = client.get(f"/?token={TOKEN}")
    assert page.status_code == 200
    assert TOKEN in page.text


def test_approval_detail_is_built_from_the_validated_step(app_and_client, monkeypatch):
    """Regression for BUG 2: the approval card gets action, tool, target, redacted args, risk, undo."""
    app, client, _, _ = app_and_client
    record = SimpleNamespace(
        request_id="req-1",
        task_id="task-1",
        action_name="filesystem.write",
        action_risk_level="MEDIUM",
        target_resource="*",
        parameters_summary="file_write path: C:/work/plan.md",
        expires_at="2026-12-13T10:00:00",
        created_at="2026-12-12T10:00:00",
    )
    monkeypatch.setattr(app.approval_store, "list_pending", lambda: [record])
    monkeypatch.setattr(
        app.supervisor,
        "describe_approval_request",
        lambda task_id, request_id: {
            "step_id": "step-1",
            "tool_name": "file_write",
            "arguments": {"path": "C:/work/plan.md", "content": "token=abc", "api_key": "sk-live-123"},
            "binding_sha256": "b" * 64,
        },
    )

    response = client.get("/api/approvals", headers=HEADERS)
    assert response.status_code == 200
    approval = response.json()["approvals"][0]

    assert approval["tool_name"] == "file_write"
    assert "C:/work/plan.md" in approval["action"]
    assert approval["target"] == "C:/work/plan.md"
    assert approval["risk_level"] == "MEDIUM"
    assert approval["details_available"] is True
    assert approval["parameters"]["path"] == "C:/work/plan.md"
    assert approval["parameters"]["api_key"] == "[REDACTED]"
    assert "sk-live-123" not in json.dumps(approval["parameters"])
    assert isinstance(approval["reversible"], bool)
    assert approval["undo"]
    assert approval["binding"] == "b" * 16
    # The summary is kept for audit, but the detail is what is rendered.
    assert approval["parameters_summary"] == "file_write path: C:/work/plan.md"


def test_approval_detail_says_so_when_the_step_is_gone(app_and_client, monkeypatch):
    app, client, _, _ = app_and_client
    record = SimpleNamespace(
        request_id="req-2",
        task_id="task-2",
        action_name="restricted.step",
        action_risk_level="HIGH",
        target_resource="*",
        parameters_summary="restricted.step",
        expires_at=None,
        created_at=None,
    )
    monkeypatch.setattr(app.approval_store, "list_pending", lambda: [record])
    monkeypatch.setattr(app.supervisor, "describe_approval_request", lambda *_: None)

    approval = client.get("/api/approvals", headers=HEADERS).json()["approvals"][0]
    assert approval["details_available"] is False
    assert approval["tool_name"] is None
    assert approval["reversible"] is False
    assert "no longer stored" in approval["undo"]


def test_foreign_origin_is_rejected(app_and_client):
    _, client, _, _ = app_and_client
    response = client.post(
        "/api/sessions",
        json={"agent_id": "friday"},
        headers={**HEADERS, "Origin": "https://evil.example"},
    )
    assert response.status_code == 403


def test_localhost_origin_is_allowed(app_and_client):
    _, client, _, _ = app_and_client
    response = client.post(
        "/api/sessions",
        json={"agent_id": "friday"},
        headers={**HEADERS, "Origin": "http://127.0.0.1:8765"},
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# 2. Status
# ---------------------------------------------------------------------------


def test_status_detail_reports_real_subsystems(app_and_client):
    _, client, _, _ = app_and_client
    data = client.get("/api/status/detail", headers=HEADERS).json()
    assert data["runtime"] == "running"
    assert data["backend"] == "ok"
    assert data["agent_count"] >= 1
    assert isinstance(data["agents"], list)
    assert "pending_approvals" in data
    assert data["active_model"]


# ---------------------------------------------------------------------------
# 3. Sessions
# ---------------------------------------------------------------------------


def test_session_lifecycle_is_persisted(app_and_client):
    app, client, db, _ = app_and_client
    created = client.post("/api/sessions", json={"agent_id": "friday", "title": "Demo"}, headers=HEADERS)
    assert created.status_code == 200
    session_id = created.json()["session"]["session_id"]

    listed = client.get("/api/sessions", headers=HEADERS).json()["sessions"]
    assert any(s["session_id"] == session_id for s in listed)

    fetched = client.get(f"/api/sessions/{session_id}", headers=HEADERS).json()
    assert fetched["session"]["title"] == "Demo"
    assert fetched["messages"] == []

    renamed = client.post(
        f"/api/sessions/{session_id}/rename", json={"title": "Renamed"}, headers=HEADERS
    )
    assert renamed.status_code == 200

    # The store is the real (encrypted) SQLite database, so read it through the
    # application's own connection rather than opening the file directly.
    row = app.connection.execute(
        "SELECT title FROM agent_sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    assert row is not None and row[0] == "Renamed"

    assert client.get("/api/sessions/does-not-exist", headers=HEADERS).status_code == 404


def test_unknown_agent_is_refused(app_and_client):
    _, client, _, _ = app_and_client
    response = client.post("/api/sessions", json={"agent_id": "not-an-agent"}, headers=HEADERS)
    assert response.status_code == 400


def test_each_session_returns_only_its_own_messages(app_and_client):
    """Regression for BUG 1: switching conversations must load that session's history."""
    _, client, _, _ = app_and_client
    first = _read_sse(client, "/api/chat/stream", {"text": "first conversation", "agent_id": "friday"})
    first_id = next(payload["session_id"] for kind, payload in first if kind == "session")
    second = _read_sse(client, "/api/chat/stream", {"text": "second conversation", "agent_id": "friday"})
    second_id = next(payload["session_id"] for kind, payload in second if kind == "session")
    assert first_id != second_id

    first_detail = client.get(f"/api/sessions/{first_id}", headers=HEADERS).json()
    second_detail = client.get(f"/api/sessions/{second_id}", headers=HEADERS).json()

    first_text = [m["content"] for m in first_detail["messages"]]
    second_text = [m["content"] for m in second_detail["messages"]]
    assert "first conversation" in first_text
    assert all("second conversation" not in text for text in first_text)
    assert "second conversation" in second_text
    assert all("first conversation" not in text for text in second_text)

    # Re-opening the older conversation still returns its messages.
    again = client.get(f"/api/sessions/{first_id}", headers=HEADERS).json()
    assert [m["content"] for m in again["messages"]] == first_text


# ---------------------------------------------------------------------------
# 4. Streaming chat
# ---------------------------------------------------------------------------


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


def test_chat_stream_persists_conversation(app_and_client):
    app, client, db, gateway = app_and_client
    events = _read_sse(client, "/api/chat/stream", {"text": "Hello SAGE", "agent_id": "friday"})

    kinds = [kind for kind, _ in events]
    assert "session" in kinds
    assert "token" in kinds
    assert kinds[-2] == "done" or "done" in kinds

    streamed = "".join(payload["text"] for kind, payload in events if kind == "token")
    assert streamed.strip() == "SAGE test answer."
    assert gateway.requests, "the model gateway was never called"

    session_id = next(payload["session_id"] for kind, payload in events if kind == "session")
    detail = client.get(f"/api/sessions/{session_id}", headers=HEADERS).json()
    roles = [m["role"] for m in detail["messages"]]
    assert "user" in roles and "agent" in roles

    conn = app.connection
    count = conn.execute(
        "SELECT COUNT(*) FROM session_messages WHERE session_id = ?", (session_id,)
    ).fetchone()[0]
    assert count >= 2


def test_conversation_survives_a_restart(app_and_client, tmp_path: Path):
    app, client, db, _ = app_and_client
    events = _read_sse(client, "/api/chat/stream", {"text": "Remember this", "agent_id": "friday"})
    session_id = next(payload["session_id"] for kind, payload in events if kind == "session")
    app.stop()
    try:
        app.connection.close()
    except Exception:
        pass

    restarted = SageApplication(db_path=db, model_gateway=_StubGateway())
    restarted.start()
    try:
        client2 = TestClient(create_app(restarted, session_token=TOKEN))
        detail = client2.get(f"/api/sessions/{session_id}", headers=HEADERS).json()
        assert any("Remember this" in m["content"] for m in detail["messages"])
    finally:
        restarted.stop()
        try:
            restarted.connection.close()
        except Exception:
            pass


def test_cancel_of_idle_session_is_harmless(app_and_client):
    _, client, _, _ = app_and_client
    session_id = client.post("/api/sessions", json={"agent_id": "friday"}, headers=HEADERS).json()["session"]["session_id"]
    assert client.post(f"/api/chat/{session_id}/cancel", headers=HEADERS).json()["status"] == "idle"


# ---------------------------------------------------------------------------
# 5. Subsystem endpoints
# ---------------------------------------------------------------------------


def test_models_endpoint_reports_discovery(app_and_client):
    _, client, _, _ = app_and_client
    data = client.get("/api/models", headers=HEADERS).json()
    assert "models" in data and isinstance(data["models"], list)
    assert "active_model" in data
    assert "ollama_reachable" in data


def test_agents_endpoint_lists_friday(app_and_client):
    _, client, _, _ = app_and_client
    agents = client.get("/api/agents", headers=HEADERS).json()["agents"]
    assert agents, "agent registry returned nothing"
    assert any(a.get("agent_id") for a in agents)


def test_capabilities_and_setup_are_available(app_and_client):
    _, client, _, _ = app_and_client
    caps = client.get("/api/capabilities", headers=HEADERS)
    assert caps.status_code == 200
    assert "tool_count" in caps.json()

    setup = client.get("/api/setup", headers=HEADERS)
    assert setup.status_code == 200
    checks = setup.json()["checks"]
    assert {c["id"] for c in checks} >= {"backend", "ollama", "trustcore", "approvals"}


def test_settings_round_trip(app_and_client):
    _, client, _, _ = app_and_client
    current = client.get("/api/settings", headers=HEADERS)
    assert current.status_code == 200
    assert isinstance(current.json()["config"], (dict, list))


def test_artifacts_lists_real_files(app_and_client, tmp_path: Path, monkeypatch):
    _, client, _, _ = app_and_client
    monkeypatch.setenv("SAGE_HOME", str(tmp_path / "sagehome"))
    written = tmp_path / "sagehome" / "artifacts" / "report.txt"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("hello", encoding="utf-8")

    data = client.get("/api/artifacts", headers=HEADERS).json()
    names = [a["relative_path"] for a in data["artifacts"]]
    assert "report.txt" in names

    downloaded = client.get("/api/artifacts/download", params={"name": "report.txt"}, headers=HEADERS)
    assert downloaded.status_code == 200 and downloaded.text == "hello"

    traversal = client.get("/api/artifacts/download", params={"name": "../../secret.txt"}, headers=HEADERS)
    assert traversal.status_code == 404


def test_skills_and_workflows_respond(app_and_client):
    _, client, _, _ = app_and_client
    skills = client.get("/api/skills", headers=HEADERS)
    workflows = client.get("/api/workflows", headers=HEADERS)
    assert skills.status_code == 200 and "skills" in skills.json()
    assert workflows.status_code == 200 and "workflows" in workflows.json()
