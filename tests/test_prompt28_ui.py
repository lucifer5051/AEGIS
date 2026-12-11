"""Prompt 28 Phase 6: Setup, Capabilities and Proposals screens (offscreen Qt)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from unittest.mock import MagicMock

import pytest


def _make_sage_app(**overrides) -> MagicMock:
    app = MagicMock()
    app.friday_handler = MagicMock()
    app.friday_handler.handle_message.return_value = "Hello from Friday"
    store = MagicMock()
    store.list_tasks.return_value = []
    store.list_task_steps.return_value = []
    app._state_store = store
    app.state_store = store
    approval_store = MagicMock()
    approval_store.list_pending.return_value = []
    app._approval_store = approval_store
    app.approval_store = approval_store
    app.model_gateway = MagicMock()
    app.supervisor = MagicMock()
    for key, value in overrides.items():
        setattr(app, key, value)
    return app


@pytest.fixture()
def qt_app():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def service():
    from src.ui.desktop.service import UiService

    return UiService(_make_sage_app())


@pytest.fixture()
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    return tmp_path


def test_setup_view_shows_level_and_context(qt_app, service, isolated_home, monkeypatch):
    from src.agent.permissions import save_level
    from src.ui.desktop.views.setup_view import SetupView

    save_level(3)
    monkeypatch.setenv("SAGE_MODEL", "qwen3.5:4b")
    view = SetupView(service)
    assert view._level == 3
    assert view._level_buttons[3].isChecked()
    texts = _all_text(view)
    assert "qwen3.5:4b" in texts
    assert "num_ctx" in texts
    assert "L3 Trusted workspace" in texts


def test_setup_view_l4_requires_a_terminal_confirmation(qt_app, service, isolated_home):
    from src.agent.permissions import load_level
    from src.ui.desktop.views.setup_view import SetupView

    view = SetupView(service)
    before = load_level().number
    view._choose_level(4)
    assert load_level().number == before  # unchanged from the GUI
    assert "FULL_AUTOMATION" in view.level_note.text()


def test_setup_view_switches_level_with_a_click(qt_app, service, isolated_home):
    from src.agent.permissions import load_level
    from src.ui.desktop.views.setup_view import SetupView

    view = SetupView(service)
    view._level_buttons[1].click()
    assert load_level().number == 1
    view._level_buttons[3].click()
    assert load_level().number == 3


def test_capabilities_view_lists_every_integration_with_setup_steps(qt_app, service, isolated_home):
    from src.integrations.catalog import load_catalog
    from src.ui.desktop.views.capabilities_view import CapabilitiesView

    catalog = load_catalog()
    view = CapabilitiesView(service)
    assert view.list_widget.count() == len(catalog)
    view.list_widget.setCurrentRow(0)
    details = view.details.toPlainText()
    assert "Setup steps:" in details
    assert "sage connect" in details or catalog[0].is_available()
    assert "permission L" in view.summary.text()


def test_proposals_view_approves_and_rejects(qt_app, service, isolated_home, monkeypatch):
    from src.agent.proposals import ProposalStore
    from src.ui.desktop.views import proposals_view as pv

    store = ProposalStore()
    first = store.create(kind="config", title="Raise tier", patch={"autonomy_profile": {"tier": 2}})
    second = store.create(kind="docs", title="Rewrite notes", after="x")

    view = pv.ProposalsView(service)
    assert view.list_widget.count() == 2
    assert "pending" in view.summary.text()

    # Approve goes through the confirmation dialog; accept it automatically.
    monkeypatch.setattr(pv.QMessageBox, "question", lambda *a, **k: pv.QMessageBox.StandardButton.Yes)
    view.list_widget.setCurrentRow(_row_for(view, first.id))
    view._approve()
    assert "Approved" in view.details.toPlainText()
    assert "Next steps:" in view.details.toPlainText()

    view.list_widget.setCurrentRow(_row_for(view, second.id))
    view._reject()
    assert view.list_widget.count() == 0
    assert [p.id for p in store.list(status="pending")] == []


def _row_for(view, proposal_id: str) -> int:
    for row, prop in enumerate(view._pending):
        if prop.id == proposal_id:
            return row
    raise AssertionError(f"{proposal_id} is not listed")


def test_main_window_has_setup_capabilities_proposals_and_level_badge(qt_app, isolated_home):
    from src.agent.permissions import save_level
    from src.ui.desktop.main_window import SageMainWindow

    save_level(3)
    window = SageMainWindow(_make_sage_app())
    assert window.stack.count() == 13
    assert "L3" in window._level_badge.text()
    window._switch_view("setup")
    assert window.stack.currentWidget() is window.view_setup
    window._switch_view("capabilities")
    assert window.stack.currentWidget() is window.view_capabilities
    window._switch_view("proposals")
    assert window.stack.currentWidget() is window.view_proposals


def test_screens_render_a_real_screenshot(qt_app, service, isolated_home, tmp_path):
    from src.ui.desktop.views.capabilities_view import CapabilitiesView
    from src.ui.desktop.views.setup_view import SetupView

    shots = tmp_path / "ui"
    shots.mkdir()
    for name, view in (("setup", SetupView(service)), ("capabilities", CapabilitiesView(service))):
        view.resize(1100, 720)
        view.show()
        qt_app.processEvents()
        path = shots / f"{name}.png"
        assert view.grab().save(str(path))
        assert Path(path).stat().st_size > 5000


def _all_text(view) -> str:
    from PySide6.QtWidgets import QLabel

    return "\n".join(label.text() for label in view.findChildren(QLabel))
