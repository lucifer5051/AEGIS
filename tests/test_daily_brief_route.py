"""Integration tests for DailyBrief chat action and GET /api/brief/daily (Round 7)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ui.routes import build_router


def _make_client() -> TestClient:
    app = FastAPI()
    router = build_router(
        get_app=lambda: object(),
        check_token=lambda request: None,
    )
    app.include_router(router)
    return TestClient(app)


def test_get_daily_brief_returns_honest_structure() -> None:
    client = _make_client()
    resp = client.get("/api/brief/daily")
    assert resp.status_code == 200
    data = resp.json()
    assert "## Daily Brief" in data["markdown"]
    assert "mail" in data["sources_unavailable"]
    assert "calendar" in data["sources_unavailable"]
    assert data["suggested_drafts"] == []
