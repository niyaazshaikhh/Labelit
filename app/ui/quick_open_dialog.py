"""VS Code-style Quick Open dialog (Ctrl+P) for files and workspaces."""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QWidget,
)

from app.db.store import DataStore
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
from app.ui.dialog_base import StyledDialog
from app.ui.icons import lucide_icon


class QuickOpenDialog(StyledDialog):
    """Fuzzy search across Workspaces and known/current-folder files (Enter to open)."""

    def __init__(self, store: DataStore, current_folder: str = "", parent: QWidget | None = None):
        super().__init__(
            "Quick Open",
            "Jump to any file or workspace",
            "search",
            parent=parent,
        )
        self.store = store
        self.current_folder = current_folder
        self.selected_kind: str = ""  # "workspace" or "file_path"
        self.selected_value: str = ""
        self.switch_to_commands: bool = False
        self._net_roots: set[str] = {os.path.normcase(r) for r in get_network_drive_roots()}
        self._skipped_network_scan: bool = False

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Go to file or workspace…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._reload)
        self.search_edit.installEventFilter(self)
        top_row.addWidget(self.search_edit, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("dlgMuted")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top_row.addWidget(self.count_label)
        self.body_layout.addLayout(top_row)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        self.list_widget.itemActivated.connect(self._choose_item)
        self.list_widget.itemClicked.connect(self._choose_item)
        self.list_widget.installEventFilter(self)
        self.body_layout.addWidget(self.list_widget, 1)

        self.network_note_label = QLabel("Network folder scan skipped (DB items shown)")
        self.network_note_label.setObjectName("dlgMuted")
        self.network_note_label.setVisible(False)
        self.body_layout.addWidget(self.network_note_label)

        self.set_footer_hint("Enter Open  ·  Home/End Jump  ·  Esc Close  ·  Ctrl+Shift+P Commands", "keyboard")
        self.footer_layout.addStretch(1)
        self.set_preferred_size(640, 520)

        self._entries: list[tuple[str, str, str, str]] = []  # (kind, value, display, search_text)
        self._load_entries()
        self.network_note_label.setVisible(self._skipped_network_scan)
        self._reload("")
        self.search_edit.setFocus()

    def _selectable_rows(self) -> list[int]:
        rows: list[int] = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it is not None and (it.flags() & Qt.ItemFlag.ItemIsSelectable) and (it.flags() & Qt.ItemFlag.ItemIsEnabled):
                rows.append(i)
        return rows

    def _move_selection(self, delta: int) -> None:
        rows = self._selectable_rows()
        if not rows:
            return
        cur = self.list_widget.currentRow()
        if cur not in rows:
            self.list_widget.setCurrentRow(rows[0] if delta >= 0 else rows[-1])
            return
        pos = rows.index(cur)
        new_pos = max(0, min(len(rows) - 1, pos + delta))
        self.list_widget.setCurrentRow(rows[new_pos])

    def _jump_edge(self, *, to_end: bool) -> None:
        rows = self._selectable_rows()
        if not rows:
            return
        self.list_widget.setCurrentRow(rows[-1] if to_end else rows[0])

    def _load_entries(self) -> None:
        from pathlib import Path

        self._entries.clear()
        self._skipped_network_scan = False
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
        # Also include immediate files in current folder if local & not yet in DB
        if self.current_folder:
            if is_network_or_unc_path(self.current_folder, self._net_roots):
                self._skipped_network_scan = True
            else:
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
            item.setToolTip(value if kind == "file_path" else display)
            self.list_widget.addItem(item)
            shown += 1
            if shown >= 120:
                break
        if shown == 0:
            empty = QListWidgetItem("No matching files or workspaces")
            empty.setFlags(empty.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
            empty.setData(Qt.ItemDataRole.UserRole, None)
            self.list_widget.addItem(empty)
            self.count_label.setText("0 matches")
        else:
            self.count_label.setText(f"{shown} match{'es' if shown != 1 else ''}")
            self.list_widget.setCurrentRow(0)

    def _choose_item(self, item: QListWidgetItem) -> None:
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, value = data
        self.selected_kind = kind
        self.selected_value = value
        self.accept()

    def _is_ctrl_shift_p(self, event: QKeyEvent) -> bool:
        mods = event.modifiers()
        return (
            event.key() == Qt.Key.Key_P
            and bool(mods & Qt.KeyboardModifier.ControlModifier)
            and bool(mods & Qt.KeyboardModifier.ShiftModifier)
            and not bool(mods & Qt.KeyboardModifier.AltModifier)
        )

    def _handoff_to_commands(self) -> None:
        self.switch_to_commands = True
        self.accept()

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.ShortcutOverride and self._is_ctrl_shift_p(event):
            event.accept()
            return True
        if etype == QEvent.Type.KeyPress:
            if self._is_ctrl_shift_p(event):
                self._handoff_to_commands()
                return True
            if obj is self.search_edit and not event.modifiers():
                key = event.key()
                if key == Qt.Key.Key_Down:
                    self._move_selection(1)
                    return True
                if key == Qt.Key.Key_Up:
                    self._move_selection(-1)
                    return True
                if key == Qt.Key.Key_Home:
                    self._jump_edge(to_end=False)
                    return True
                if key == Qt.Key.Key_End:
                    self._jump_edge(to_end=True)
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._is_ctrl_shift_p(event):
            self._handoff_to_commands()
            return
        key = event.key()
        if key == Qt.Key.Key_Down:
            self._move_selection(1)
            return
        if key == Qt.Key.Key_Up:
            self._move_selection(-1)
            return
        if key == Qt.Key.Key_Home:
            self._jump_edge(to_end=False)
            return
        if key == Qt.Key.Key_End:
            self._jump_edge(to_end=True)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self.list_widget.currentItem()
            if item is not None:
                self._choose_item(item)
                return
        super().keyPressEvent(event)
