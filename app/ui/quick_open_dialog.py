"""VS Code-style Quick Open dialog (Ctrl+P) for files and workspaces."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.ui.icons import lucide_icon


class QuickOpenDialog(QDialog):
    """Fuzzy search across Workspaces and known/current-folder files (Enter to open)."""

    def __init__(self, store: DataStore, current_folder: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Quick Open")
        self.resize(520, 400)
        self.store = store
        self.current_folder = current_folder
        self.selected_kind: str = ""  # "workspace" or "file_path"
        self.selected_value: str = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Go to file or workspace… (type to filter)")
        self.search_edit.textChanged.connect(self._reload)
        lay.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.itemActivated.connect(self._choose_item)
        self.list_widget.itemClicked.connect(self._choose_item)
        lay.addWidget(self.list_widget, 1)

        hint = QLabel("Enter to open  ·  Esc to close  ·  Ctrl+Shift+P for commands")
        hint.setObjectName("mutedLabel")
        hint.setStyleSheet("font-size: 8pt;")
        lay.addWidget(hint)

        self._entries: list[tuple[str, str, str, str]] = []  # (kind, value, display, search_text)
        self._load_entries()
        self._reload("")
        self.search_edit.setFocus()

    def _load_entries(self) -> None:
        from pathlib import Path

        self._entries.clear()
        for ws in self.store.list_workspaces():
            name = ws.get("name") or "Workspace"
            kind_tag = "Temp Workspace" if ws.get("is_temp") else "Workspace"
            self._entries.append(
                ("workspace", ws["id"], f"{name}  —  {kind_tag}", f"workspace {name}".lower())
            )
        seen_paths: set[str] = set()
        # Files from DB (recent/labeled first)
        for rec in self.store.search_files(query="", limit=200):
            p = rec.get("resolved_path") or ""
            if not p:
                continue
            key = p.lower()
            if key in seen_paths:
                continue
            seen_paths.add(key)
            label = rec.get("name") or Path(p).name
            rel = rec.get("rel_path") or p
            brand = (rec.get("client_brand") or "").strip()
            extra = f"  [{brand}]" if brand else ""
            self._entries.append(
                ("file_path", p, f"{label}{extra}  —  {rel}", f"{label} {rel} {brand}".lower())
            )
        # Also include immediate files in current folder if not yet in DB
        if self.current_folder:
            cur = Path(self.current_folder)
            if cur.is_dir():
                try:
                    for entry in sorted(cur.iterdir(), key=lambda x: x.name.lower())[:200]:
                        if not entry.is_file():
                            continue
                        p = str(entry)
                        if p.lower() in seen_paths:
                            continue
                        seen_paths.add(p.lower())
                        self._entries.append(
                            ("file_path", p, f"{entry.name}  —  {cur.name}", f"{entry.name} {cur}".lower())
                        )
                except OSError:
                    pass

    def _reload(self, query: str) -> None:
        q = (query or "").strip().lower()
        tokens = q.split()
        self.list_widget.clear()
        ic_ws = lucide_icon("layers", size=14)
        ic_file = lucide_icon("file", size=14)
        shown = 0
        for kind, value, display, hay in self._entries:
            if tokens and not all(t in hay for t in tokens):
                continue
            item = QListWidgetItem(ic_ws if kind == "workspace" else ic_file, display)
            item.setData(Qt.ItemDataRole.UserRole, (kind, value))
            self.list_widget.addItem(item)
            shown += 1
            if shown >= 120:
                break
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _choose_item(self, item: QListWidgetItem) -> None:
        kind, value = item.data(Qt.ItemDataRole.UserRole)
        self.selected_kind = kind
        self.selected_value = value
        self.accept()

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
                self._choose_item(item)
                return
        super().keyPressEvent(event)
