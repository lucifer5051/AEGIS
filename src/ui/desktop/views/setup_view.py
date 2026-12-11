"""SetupView - first-run setup at a glance (Prompt 28 Phase 6).

One screen answers: which model, how much context it really has, which level SAGE
is allowed at, which integrations are connected, and what is still missing.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.ui.desktop.service import UiService
from src.ui.desktop.theme import (
    ACCENT_AMBER,
    ACCENT_GREEN,
    ACCENT_PURPLE,
    ACCENT_RED,
    BG_CARD,
    BG_MAIN,
    BORDER_SUBTLE,
    TEXT_DIM,
    TEXT_PRIMARY,
)


class _SetupCard(QFrame):
    def __init__(self, title: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            f"background-color: {BG_CARD}; border: 1px solid {BORDER_SUBTLE}; "
            f"border-radius: 8px;"
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 12, 14, 12)
        self._layout.setSpacing(6)
        header = QLabel(title)
        header.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {TEXT_DIM};")
        self._layout.addWidget(header)

    def add_line(self, text: str, color: Optional[str] = None) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(f"font-size: 13px; color: {color or TEXT_PRIMARY};")
        self._layout.addWidget(label)
        return label


class SetupView(QWidget):
    """Guided readiness screen: model, context, level, integrations."""

    LEVEL_NAMES = {
        1: "L1 Read-only",
        2: "L2 Ask first",
        3: "L3 Trusted workspace",
        4: "L4 Full automation",
    }

    def __init__(self, service: UiService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._service = service
        self._level = 2
        self.setStyleSheet(f"background-color: {BG_MAIN};")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(14)

        title = QLabel("Setup")
        title.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {TEXT_PRIMARY};")
        root.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        holder.setStyleSheet("background: transparent;")
        self._cards = QVBoxLayout(holder)
        self._cards.setContentsMargins(0, 0, 0, 0)
        self._cards.setSpacing(12)

        self.card_model = _SetupCard("MODEL & CONTEXT")
        self.card_level = _SetupCard("PERMISSION LEVEL")
        self.card_integrations = _SetupCard("INTEGRATIONS")

        # Level buttons
        level_row = QHBoxLayout()
        level_row.setSpacing(8)
        self._level_buttons: Dict[int, QPushButton] = {}
        for number, name in self.LEVEL_NAMES.items():
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setFixedHeight(30)
            btn.clicked.connect(lambda _=False, n=number: self._choose_level(n))
            self._level_buttons[number] = btn
            level_row.addWidget(btn)
        level_row.addStretch()
        self.card_level._layout.addLayout(level_row)
        self.level_note = self.card_level.add_line("", TEXT_DIM)

        self._cards.addWidget(self.card_model)
        self._cards.addWidget(self.card_level)
        self._cards.addWidget(self.card_integrations)
        self._cards.addStretch()

        scroll.setWidget(holder)
        root.addWidget(scroll, stretch=1)

        refresh = QPushButton("Refresh")
        refresh.setFixedWidth(120)
        refresh.clicked.connect(self.refresh)
        root.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignRight)

        self.refresh()

    # ------------------------------------------------------------------
    def _choose_level(self, number: int) -> None:
        from src.agent.permissions import get_level, save_level

        if number == 4:
            self.level_note.setText(
                "L4 needs typed confirmation: run `sage level 4` in a terminal (type FULL_AUTOMATION)."
            )
            self._sync_level_buttons()
            return
        save_level(number)
        self.refresh()

    def _sync_level_buttons(self) -> None:
        for number, btn in self._level_buttons.items():
            btn.setChecked(number == self._level)

    def refresh(self) -> None:
        from src.agent.permissions import load_level
        from src.agent.context_window import context_report

        try:
            level = load_level()
            self._level = level.number
        except Exception:
            level = None
        self._sync_level_buttons()

        # Model & context
        model = self._detect_model()
        self._clear(self.card_model)
        self.card_model.add_line(f"Model: {model}")
        try:
            report = context_report(model)
            limit = report["model_limit"] if report["model_limit"] is not None else "unknown"
            color = ACCENT_AMBER if report["warn"] else ACCENT_GREEN
            self.card_model.add_line(
                f"Model limit: {limit} tokens  |  num_ctx configured: {report['configured']}  |  "
                f"effective: {report['effective']}",
                color,
            )
            for note in report["notes"]:
                self.card_model.add_line(note, ACCENT_AMBER)
        except Exception as exc:
            self.card_model.add_line(f"Context check failed: {exc}", ACCENT_AMBER)

        # Level
        if level is not None:
            self.level_note.setText(
                f"Current: {self.LEVEL_NAMES.get(level.number, level.number)} - trust tier {level.tier.name}. "
                "CRITICAL actions always ask."
            )

        # Integrations
        self._clear(self.card_integrations)
        try:
            from src.integrations.catalog import load_catalog

            catalog = load_catalog()
            ready = [i for i in catalog if i.is_available()]
            self.card_integrations.add_line(
                f"{len(ready)} of {len(catalog)} integrations are available locally.", ACCENT_GREEN
            )
            missing = [i for i in catalog if not i.is_available()][:4]
            for item in missing:
                self.card_integrations.add_line(f"Needs setup: {item.name} - {item.enables}", ACCENT_AMBER)
            if missing:
                self.card_integrations.add_line(
                    "Open Capabilities for the exact steps, or run: sage connect <id>", TEXT_DIM
                )
        except Exception as exc:
            self.card_integrations.add_line(f"Catalog unavailable: {exc}", ACCENT_RED)

    def _detect_model(self) -> str:
        import os

        candidate = os.environ.get("SAGE_MODEL", "").strip()
        if candidate:
            return candidate
        try:
            from src.models.registry import ModelRegistry  # type: ignore

            registry = ModelRegistry()
            models = registry.list_models()
            if models:
                return getattr(models[0], "model_id", str(models[0]))
        except Exception:
            pass
        return "qwen3.5:4b"

    @staticmethod
    def _clear(card: _SetupCard) -> None:
        layout = card._layout
        while layout.count() > 1:  # keep the header
            item = layout.takeAt(1)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
