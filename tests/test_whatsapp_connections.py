"""BUG 5 regressions: the Connections page reports real WhatsApp state.

No bridge process is started here; these cover the honesty rules — never
"connected" without a saved session, simulation clearly labelled, contacts
capped and masked, and a failed start showing the real error.
"""

from __future__ import annotations

from pathlib import Path

from src.storage.database import initialize_runtime_database
from src.ui.whatsapp_connections import MAX_WHATSAPP_CONTACTS, WhatsAppConnectionManager


def _manager(tmp_path: Path) -> WhatsAppConnectionManager:
    db = initialize_runtime_database(
        tmp_path / "connections.db", migrations_dir=Path(__file__).parent.parent / "migrations"
    )
    db.close()
    auth_dir = tmp_path / "session"
    auth_dir.mkdir(exist_ok=True)
    return WhatsAppConnectionManager(
        project_root=Path(__file__).parent.parent,
        database_path=tmp_path / "connections.db",
        auth_dir=auth_dir,
    )


def test_missing_session_is_never_reported_connected(tmp_path):
    manager = _manager(tmp_path)
    status = manager.status()
    assert status["state"] == "not_connected"
    assert status["paired"] is False
    assert status["process_running"] is False


def test_saved_session_reports_connected(tmp_path):
    manager = _manager(tmp_path)
    (manager._auth_dir / "creds.json").write_text("{}", encoding="utf-8")
    status = manager.status()
    assert status["state"] == "connected"
    assert status["paired"] is True


def test_simulation_is_persisted_and_labelled(tmp_path):
    manager = _manager(tmp_path)
    on = manager.set_simulation(True)
    assert on["simulation"] is True
    assert on["state"] == "simulation"
    assert "simulated" in on["detail"].lower()

    again = _manager(tmp_path).status()
    assert again["simulation"] is True

    off = manager.set_simulation(False)
    assert off["simulation"] is False
    assert off["state"] != "simulation"


def test_contacts_are_capped_and_masked(tmp_path):
    manager = _manager(tmp_path)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    with manager._db() as conn:
        for index in range(20):
            conn.execute(
                "INSERT INTO whatsapp_contact_settings (contact_jid, label, style_mode, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (f"91987654{index:04d}@s.whatsapp.net", f"Contact {index}", "normal", now),
            )
    contacts = manager.contacts()
    assert len(contacts) == MAX_WHATSAPP_CONTACTS
    assert all("****" in contact["jid"] for contact in contacts)


def test_connect_failure_shows_the_real_reason(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    monkeypatch.setattr(
        "src.ui.whatsapp_connections.shutil.which", lambda name: None, raising=False
    )
    status = manager.connect()
    assert status["state"] == "error"
    assert "Node.js" in status["detail"]


def test_connection_endpoints_serve_real_state(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.ui import routes as routes_mod
    from src.ui.whatsapp_connections import WhatsAppConnectionManager

    manager = _manager(tmp_path)

    app_obj = FastAPI()
    app_obj._whatsapp_connection_manager = manager
    app_obj.include_router(routes_mod.build_router(lambda: app_obj, lambda request: None))
    client = TestClient(app_obj)

    status = client.get("/api/connections/whatsapp").json()
    assert status["state"] == "not_connected"
    assert status["contacts"] == []
    assert status["max_contacts"] == MAX_WHATSAPP_CONTACTS

    turned_on = client.post(
        "/api/connections/whatsapp/simulation", json={"enabled": True}
    ).json()
    assert turned_on["state"] == "simulation"
    assert manager.simulation_enabled() is True

    stopped = client.post("/api/connections/whatsapp/disconnect").json()
    assert stopped["process_running"] is False


def test_owner_number_is_validated_and_stored_masked(tmp_path):
    manager = _manager(tmp_path)
    assert manager.owner_jid() == ""

    rejected = manager.set_owner_number("12ab")
    assert rejected["owner_saved"] is False
    assert "country code" in rejected["detail"].lower()
    assert manager.owner_jid() == ""

    saved = manager.set_owner_number("+91 98765 43210")
    assert saved["owner_saved"] is True
    assert manager.owner_jid() == "919876543210@s.whatsapp.net"
    for entry in saved["contacts"]:
        assert entry["jid"] != manager.owner_jid()


def test_zero_contacts_pairs_but_allowlist_stays_empty(tmp_path):
    """Pairing with no contacts is allowed; nothing may be sent or received
    until a contact is approved, so the bridge allowlist must be empty."""
    import json

    from src.gateway.baileys_sidecar import generate_allowlist_file

    out = generate_allowlist_file([], owner_jid=None, output_path=tmp_path / "allow.json")
    payload = json.loads(Path(out).read_text(encoding="utf-8"))
    entries = payload["allowed"] if isinstance(payload, dict) else payload
    assert entries == []


def test_gateway_enables_without_contacts_or_owner():
    """Linking never needs an allowlist or an owner number (SAGE fix item 3)."""
    from src.config.models import WhatsAppConfig

    cfg = WhatsAppConfig(enabled=True, allowed_jids=[], owner_jid=None)

    assert cfg.enabled is True
    assert cfg.allowed_jids == []
    assert cfg.owner_jid is None


def test_bad_jid_still_rejected_when_given():
    import pydantic
    import pytest

    from src.config.models import WhatsAppConfig

    with pytest.raises(pydantic.ValidationError):
        WhatsAppConfig(enabled=True, allowed_jids=["not a jid"])


def test_pydantic_url_is_stripped_from_surfaced_errors():
    from src.ui.whatsapp_connections import _plain_error

    raw = (
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1, in <module>\n'
        "1 validation error for WhatsAppConfig\n"
        "allowed_jids.0\n"
        "  Value error, 'not a jid' is not a valid WhatsApp JID "
        "[type=value_error, input_value='not a jid', input_type=str]\n"
        "    For further information visit https://errors.pydantic.dev/2.5/v/value_error\n"
    )

    cleaned = _plain_error(raw)

    assert "errors.pydantic.dev" not in cleaned
    assert "Traceback" not in cleaned
    assert "not a jid" in cleaned
    assert len(cleaned) <= 500
