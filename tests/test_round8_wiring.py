"""Tests for Round 8 Item 5: wired Agent Skills API, ModelRouter persistence, and UI routes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.models.registry import ModelRegistry
from src.models.router import ModelRouter
from src.ui.routes import build_router


def test_agent_skills_endpoints_list_metadata_and_lazy_load_body() -> None:
    app = FastAPI()
    fake_app = SimpleNamespace(skill_registry=None, model_gateway=None)
    app.include_router(build_router(get_app=lambda: fake_app, check_token=lambda req: None))
    client = TestClient(app)

    res = client.get("/api/skills")
    assert res.status_code == 200
    agent_skills = res.json()["agent_skills"]
    names = {s["name"] for s in agent_skills}
    assert "make-report-pdf" in names
    assert all("body" not in s for s in agent_skills)

    detail = client.get("/api/skills/agent/make-report-pdf")
    assert detail.status_code == 200
    assert "## Tools" in detail.json()["body"]

    missing = client.get("/api/skills/agent/no-such-skill")
    assert missing.status_code == 404


def test_model_router_task_mappings_persist_and_roundtrip_via_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    m_router = ModelRouter(ModelRegistry())
    fake_app = SimpleNamespace(model_gateway=SimpleNamespace(router=m_router), skill_registry=None)
    app = FastAPI()
    app.include_router(build_router(get_app=lambda: fake_app, check_token=lambda req: None))
    client = TestClient(app)

    put_res = client.put("/api/models/routing", json={"mappings": {"CODING": "qwen3.5:4b"}})
    assert put_res.status_code == 200
    assert put_res.json()["mappings"]["CODING"] == "qwen3.5:4b"

    # Reload into a brand-new router instance to confirm persistence on disk
    reloaded = ModelRouter(ModelRegistry())
    assert reloaded.load_task_mappings() is True
    assert reloaded.get_task_mappings()["CODING"] == "qwen3.5:4b"
