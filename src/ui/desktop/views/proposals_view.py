"""ProposalsView - review SAGE's own proposed changes (Prompt 28 Phase 6).

Shows pending proposals, their before/after text and config patch, and lets the
owner approve or reject. Approving shows the exact effect and the risk/location
information the proposal store returns; nothing here claims an unapplied change.
"""
from __future__ import annotations

from typing import Any, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.ui.desktop.service import UiService
from src.ui.desktop.theme import (
    ACCENT_AMBER,
    ACCENT_GREEN,
    ACCENT_RED,
    BG_CARD,
    BG_MAIN,
    BORDER_SUBTLE,
    TEXT_DIM,
    TEXT_PRIMARY,
)


class ProposalsView(QWidget):
    def __init__(self, service: UiService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._service = service
        self._pending: List[Any] = []
        self.setStyleSheet(f"background-color: {BG_MAIN};")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Proposals")
        title.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {TEXT_PRIMARY};")
        header.addWidget(title)
        header.addStretch()
        self.summary = QLabel("")
        self.summary.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px;")
        header.addWidget(self.summary)
        for label, slot, color in (
            ("Approve", self._approve, ACCENT_GREEN),
            ("Reject", self._reject, ACCENT_RED),
            ("Refresh", self.refresh, None),
        ):
            btn = QPushButton(label)
            btn.setFixedWidth(96)
            if color:
                btn.setStyleSheet(f"QPushButton {{ color: {color}; }}")
            btn.clicked.connect(slot)
            header.addWidget(btn)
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

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        from src.agent.proposals import ProposalStore

        try:
            self._pending = ProposalStore().list(status="pending")
        except Exception as exc:
            self._pending = []
            self.details.setPlainText(f"Proposal store unavailable: {exc}")
        self.list_widget.clear()
        for prop in self._pending:
            entry = QListWidgetItem(f"[{prop.kind}] {prop.title}  ({prop.id})")
            entry.setData(Qt.ItemDataRole.UserRole, prop.id)
            self.list_widget.addItem(entry)
        self.summary.setText(f"{len(self._pending)} pending")
        if self._pending:
            self.list_widget.setCurrentRow(0)
        if not self._pending:
            self.details.setPlainText(
                "No pending proposals.\n\nSAGE writes here when it wants to change its own "
                "configuration or skills (tool: propose_change). Nothing changes without approval."
            )

    def _selected_id(self) -> Optional[str]:
        row = self.list_widget.currentRow()
        if row < 0 or row >= len(self._pending):
            return None
        return self._pending[row].id

    def _show_details(self, row: int) -> None:
        if row < 0 or row >= len(self._pending):
            return
        from src.agent.proposals import ProposalStore

        prop = self._pending[row]
        try:
            self.details.setPlainText(ProposalStore().render_markdown(prop))
        except Exception as exc:
            self.details.setPlainText(f"Could not render proposal: {exc}")

    def _approve(self) -> None:
        from src.agent.proposals import ProposalStore

        prop_id = self._selected_id()
        if not prop_id:
            return
        try:
            store = ProposalStore()
            prop = store.get(prop_id)
            answer = QMessageBox.question(
                self,
                "Approve proposal",
                f"Approve \"{prop.title}\"?\n\nKind: {prop.kind}\nTarget: {prop.target or '-'}\n\n"
                "Approving records the decision and prints what still has to be done.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            result = store.approve(prop_id)
            self.refresh()
            self.details.setPlainText(
                f"Approved {prop_id}: {prop.title}\n\nNext steps:\n"
                + "\n".join(f"  - {step}" for step in result["steps"])
            )
        except Exception as exc:
            QMessageBox.warning(self, "Approve failed", str(exc))
            self.refresh()

    def _reject(self) -> None:
        from src.agent.proposals import ProposalStore

        prop_id = self._selected_id()
        if not prop_id:
            return
        try:
            ProposalStore().reject(prop_id)
        except Exception as exc:
            QMessageBox.warning(self, "Reject failed", str(exc))
        self.refresh()
