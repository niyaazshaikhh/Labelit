"""Searchable Command List (Ctrl+K)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QWidget,
)

from app.ui.dialog_base import StyledDialog


@dataclass
class CommandEntry:
    title: str
    group: str
    shortcut: str
    action: Callable[[], None]


class CommandPaletteDialog(StyledDialog):
    """Fuzzy-searchable list of every app command with keyboard shortcut hints."""

    def __init__(self, commands: list[CommandEntry], parent: QWidget | None = None):
        super().__init__(
            "Command List",
            "Type to filter commands · Enter to run",
            "terminal",
            parent=parent,
        )
        self._commands = commands

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Type a command (e.g. dark, job, backup, search)…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._reload)
        self.body_layout.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.itemActivated.connect(self._run_item)
        self.list_widget.itemClicked.connect(self._run_item)
        self.body_layout.addWidget(self.list_widget, 1)

        self.set_footer_hint("↑/↓ Select  ·  Enter Run  ·  Esc Close", "keyboard")
        self.footer_layout.addStretch(1)
        self.set_preferred_size(520, 440)

        self._reload("")
        self.search_edit.setFocus()

    def _reload(self, query: str) -> None:
        q = (query or "").strip().lower()
        self.list_widget.clear()
        for cmd in self._commands:
            haystack = f"{cmd.group} {cmd.title} {cmd.shortcut}".lower()
            if q and not all(tok in haystack for tok in q.split()):
                continue
            sc = f"   [{cmd.shortcut}]" if cmd.shortcut else ""
            item = QListWidgetItem(f"{cmd.group}:  {cmd.title}{sc}")
            item.setData(Qt.ItemDataRole.UserRole, cmd)
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _run_item(self, item: QListWidgetItem) -> None:
        cmd: CommandEntry = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
        if cmd:
            cmd.action()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Down and self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(
                min(self.list_widget.count() - 1, self.list_widget.currentRow() + 1)
            )
            return
        if event.key() == Qt.Key.Key_Up and self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(max(0, self.list_widget.currentRow() - 1))
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self.list_widget.currentItem()
            if item is not None:
                self._run_item(item)
                return
        super().keyPressEvent(event)
