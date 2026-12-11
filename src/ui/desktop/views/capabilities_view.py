"""CapabilitiesView - what SAGE can do right now and what is missing (Prompt 28 Phase 6).

Lists local integrations with their honest status, the active tool count and
permission level, and for anything missing shows the exact setup steps.
"""
from __future__ import annotations

from typing import Any, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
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

_STATUS_COLORS = {
    "IMPLEMENTED_TESTED": ACCENT_GREEN,
    "IMPLEMENTED_NOT_LIVE": ACCENT_AMBER,
    "NEEDS_CONNECTOR": ACCENT_AMBER,
    "NOT_IMPLEMENTED": ACCENT_RED,
}


class CapabilitiesView(QWidget):
    def __init__(self, service: UiService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._service = service
        self._catalog: List[Any] = []
        self.setStyleSheet(f"background-color: {BG_MAIN};")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Capabilities")
        title.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {TEXT_PRIMARY};")
        header.addWidget(title)
        header.addStretch()
        self.summary = QLabel("")
        self.summary.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px;")
        header.addWidget(self.summary)
        refresh = QPushButton("Refresh")
        refresh.setFixedWidth(100)
        refresh.clicked.connect(self.refresh)
        header.addWidget(refresh)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet(
            f"QListWidget {{ background-color: {BG_CARD}; border: 1px solid {BORDER_SUBTLE}; "
            f"border-radius: 8px; color: {TEXT_PRIMARY}; padding: 6px; }}"
        )
        self.list_widget.currentRowChanged.connect(self._show_details)
        body.addWidget(self.list_widget, stretch=2)

        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setStyleSheet(
            f"QTextEdit {{ background-color: {BG_CARD}; border: 1px solid {BORDER_SUBTLE}; "
            f"border-radius: 8px; color: {TEXT_PRIMARY}; padding: 8px; font-size: 12px; }}"
        )
        body.addWidget(self.details, stretch=3)
        root.addLayout(body, stretch=1)

        self.refresh()

    def refresh(self) -> None:
        from src.agent.permissions import load_level

        try:
            from src.integrations.catalog import load_catalog

            self._catalog = load_catalog()
        except Exception as exc:
            self._catalog = []
            self.details.setPlainText(f"Catalog unavailable: {exc}")
        self.list_widget.clear()
        for item in self._catalog:
            entry = QListWidgetItem(f"{item.name}  -  {item.status}")
            entry.setData(Qt.ItemDataRole.UserRole, item.id)
            self.list_widget.addItem(entry)

        if self._catalog:
            self.list_widget.setCurrentRow(0)
        tool_count = self._tool_count()
        try:
            level = load_level()
            level_text = f"permission L{level.number} ({level.tier.name})"
        except Exception:
            level_text = "permission level unknown"
        ready = len([i for i in self._catalog if i.is_available()])
        self.summary.setText(
            f"{ready}/{len(self._catalog)} integrations  |  {tool_count} tools  |  {level_text}"
        )

    def _tool_count(self) -> int:
        try:
            broker = getattr(self._service, "_sage_app", None)
            broker = getattr(broker, "_tool_broker", None)
            tools = broker.list_tools() if broker is not None and hasattr(broker, "list_tools") else []
            return len(tools)
        except Exception:
            return 0

    def _show_details(self, row: int) -> None:
        if row < 0 or row >= len(self._catalog):
            self.details.setPlainText("")
            return
        item = self._catalog[row]
        lines = [
            f"{item.name}  ({item.status})",
            f"Enables: {item.enables}",
            f"Type: {item.type}",
            "",
        ]
        if item.risk_notes:
            lines += [f"Risk notes: {item.risk_notes}", ""]
        if item.required_env:
            lines += ["Required settings: " + ", ".join(item.required_env), ""]
        lines.append("Setup steps:")
        for idx, step in enumerate(item.setup_steps, 1):
            lines.append(f"  {idx}. {step}")
        if not item.is_available():
            lines += ["", f"CLI: sage connect {item.id}"]
        self.details.setPlainText("\n".join(lines))
