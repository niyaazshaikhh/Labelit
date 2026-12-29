"""Global FTS5 search & filter tab across all tracked files."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import extract_ref_ids, note_plain_display
from app.db.store import DataStore
from app.services.win_nav import reveal_in_windows_explorer
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_icon, status_tooltip
from app.ui.widgets import CollapsibleSection

_STATUS_SORT_ORDER = {"unlabeled": 0, "in_progress": 1, "done": 2}
_ROLE_PATH = Qt.ItemDataRole.UserRole + 1
_ROLE_STATUS_RANK = Qt.ItemDataRole.UserRole + 1


class _StatusTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts semantically: unlabeled < in_progress < done."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        a = self.data(_ROLE_STATUS_RANK)
        b = other.data(_ROLE_STATUS_RANK)
        if a is not None and b is not None:
            return int(a) < int(b)
        return super().__lt__(other)


class SearchPane(QWidget):
    """Search across filenames, brands, tags, notes, and jobs/groups."""

    open_file_requested = Signal(str)  # file_id
    reveal_in_browser_requested = Signal(str)  # resolved_path
    add_to_workspace_requested = Signal(str)  # resolved_path
    status_message = Signal(str)

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._workspace_name_getter = lambda: "Workspace"
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self.run_search)
        self._build_ui()
        self.apply_theme("dark")

    def set_workspace_name_getter(self, getter) -> None:
        self._workspace_name_getter = getter

    def focus_query(self) -> None:
        self.query_edit.setFocus()
        self.query_edit.selectAll()

    def refresh_if_visible(self) -> None:
        if self.isVisible():
            self.refresh_filter_choices()
            self.run_search()

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.refresh_filter_choices()
        self.run_search()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        row1 = QHBoxLayout()
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText("Search all labeled files (name, brand, tags, note, job)...")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.textChanged.connect(self._schedule_search)
        self.query_edit.returnPressed.connect(self.run_search)
        self.query_edit.installEventFilter(self)

        self.status_combo = QComboBox()
        self.status_combo.addItem("Any status", "")
        self.status_combo.addItem(status_shape_icon("unlabeled", size=13), "Unlabeled", "unlabeled")
        self.status_combo.addItem(status_shape_icon("in_progress", size=13), "In Progress", "in_progress")
        self.status_combo.addItem(status_shape_icon("done", size=13), "Done", "done")
        self.status_combo.currentIndexChanged.connect(self.run_search)

        self.search_btn = QPushButton()
        self.search_btn.setObjectName("iconBtn")
        self.search_btn.setFixedSize(26, 26)
        self.search_btn.setToolTip("Search all labeled files (Enter)")
        self.search_btn.clicked.connect(self.run_search)
        self.reset_btn = QPushButton()
        self.reset_btn.setObjectName("iconBtn")
        self.reset_btn.setFixedSize(26, 26)
        self.reset_btn.setToolTip("Clear search and filters")
        self.reset_btn.clicked.connect(self.reset_filters)
        row1.addWidget(self.query_edit, 1)
        row1.addWidget(self.status_combo)
        row1.addWidget(self.search_btn)
        row1.addWidget(self.reset_btn)
        layout.addLayout(row1)

        # Collapsible extra filters
        self.more_filters = CollapsibleSection("More filters", expanded=False)
        self.more_filters.setToolTip("Filter by tag, job, file type, or notes")
        row2 = QHBoxLayout()
        self.tag_combo = QComboBox()
        self.tag_combo.setMinimumWidth(130)
        self.tag_combo.currentIndexChanged.connect(self.run_search)

        self.group_combo = QComboBox()
        self.group_combo.setMinimumWidth(150)
        self.group_combo.currentIndexChanged.connect(self.run_search)

        self.ext_edit = QLineEdit()
        self.ext_edit.setPlaceholderText("Ext (e.g. .cdr)")
        self.ext_edit.setFixedWidth(105)
        self.ext_edit.textChanged.connect(self._on_ext_changed)
        self.ext_edit.returnPressed.connect(self.run_search)
        self.ext_edit.installEventFilter(self)

        self.has_note_chk = QCheckBox("Has note")
        self.has_note_chk.toggled.connect(self.run_search)

        row2.addWidget(self.tag_combo)
        row2.addWidget(self.group_combo)
        row2.addWidget(self.ext_edit)
        row2.addWidget(self.has_note_chk)
        row2.addStretch()
        self.more_filters.content_layout.addLayout(row2)
        layout.addWidget(self.more_filters)

        self.count_label = QLabel("")
        self.count_label.setObjectName("mutedLabel")
        layout.addWidget(self.count_label)

        self.empty_state = QWidget()
        empty_lay = QHBoxLayout(self.empty_state)
        empty_lay.setContentsMargins(0, 2, 0, 2)
        empty_lay.setSpacing(8)
        self.empty_hint = QLabel("No labeled files yet. Label a file in the Files tab first.")
        self.empty_hint.setObjectName("mutedLabel")
        self.empty_hint.setWordWrap(True)
        self.clear_filters_btn = QPushButton("Clear Filters")
        self.clear_filters_btn.setToolTip("Clear search text and all active filters")
        self.clear_filters_btn.clicked.connect(self.reset_filters)
        self.clear_filters_btn.setVisible(False)
        empty_lay.addWidget(self.empty_hint, 1)
        empty_lay.addWidget(self.clear_filters_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.empty_state.setVisible(False)
        layout.addWidget(self.empty_state)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["File", "Brand", "", "Production", "Tags", "Note"])
        shdr = self.table.horizontalHeaderItem(2)
        if shdr is not None:
            shdr.setIcon(lucide_icon("circle-check", size=13, color=self._colors["muted"]))
            shdr.setToolTip("Status: ○ Unlabeled · ◐ In Progress · ✓ Done")
            shdr.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setColumnWidth(2, 36)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu_requested)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._on_open_row)
        self.table.installEventFilter(self)
        layout.addWidget(self.table, 1)

        self.refresh_filter_choices()

    def refresh_filter_choices(self) -> None:
        cur_tag = str(self.tag_combo.currentData() or "")
        self.tag_combo.blockSignals(True)
        self.tag_combo.clear()
        self.tag_combo.addItem("Any tag", "")
        for tag in self.store.list_all_tags():
            self.tag_combo.addItem(tag, tag)
        idx = max(0, self.tag_combo.findData(cur_tag))
        self.tag_combo.setCurrentIndex(idx)
        self.tag_combo.blockSignals(False)

        cur_grp = str(self.group_combo.currentData() or "")
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem("Any job / group", "")
        for g in self.store.list_groups():
            kind = "Job" if g["kind"] == "job" else "Group"
            self.group_combo.addItem(f"[{kind}] {g['name']}", g["id"])
        idx = max(0, self.group_combo.findData(cur_grp))
        self.group_combo.setCurrentIndex(idx)
        self.group_combo.blockSignals(False)

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        c = theme_colors(self._eff_theme)
        self._colors = c
        self.search_btn.setIcon(lucide_icon("search", color=c["text"], size=14))
        self.reset_btn.setIcon(lucide_icon("x", color=c["text"], size=14))
        self.clear_filters_btn.setIcon(lucide_icon("x", color=c["text"], size=12))
        self.more_filters.toggle_btn.setStyleSheet(
            f"QToolButton {{ background: transparent; color: {c['text']}; border: none; font-weight: 600; padding: 3px 2px; }}"
            f"QToolButton:hover {{ background: {c['hover_bg']}; border-radius: 4px; }}"
        )
        shdr = self.table.horizontalHeaderItem(2)
        if shdr is not None:
            shdr.setIcon(lucide_icon("circle-check", size=13, color=c["muted"]))
        for r in range(self.table.rowCount()):
            st_item = self.table.item(r, 2)
            if st_item is not None:
                st_key = str(st_item.data(Qt.ItemDataRole.UserRole) or "unlabeled")
                st_item.setIcon(status_shape_icon(st_key, size=14))

    def _on_ext_changed(self) -> None:
        self._update_more_filters_label()
        self._schedule_search()

    def _schedule_search(self) -> None:
        self._search_timer.start()

    def _active_secondary_filter_count(self) -> int:
        count = 0
        if str(self.tag_combo.currentData() or ""):
            count += 1
        if str(self.group_combo.currentData() or ""):
            count += 1
        if self.ext_edit.text().strip():
            count += 1
        if self.has_note_chk.isChecked():
            count += 1
        return count

    def _has_any_active_filter(self) -> bool:
        return bool(
            self.query_edit.text().strip()
            or str(self.status_combo.currentData() or "")
            or self._active_secondary_filter_count() > 0
        )

    def _update_more_filters_label(self) -> None:
        n = self._active_secondary_filter_count()
        self.more_filters.toggle_btn.setText(f"More filters · {n} active" if n > 0 else "More filters")

    def reset_filters(self) -> None:
        self._search_timer.stop()
        self.query_edit.blockSignals(True)
        self.ext_edit.blockSignals(True)
        self.status_combo.blockSignals(True)
        self.tag_combo.blockSignals(True)
        self.group_combo.blockSignals(True)
        self.has_note_chk.blockSignals(True)
        try:
            self.query_edit.clear()
            self.status_combo.setCurrentIndex(0)
            self.tag_combo.setCurrentIndex(0)
            self.group_combo.setCurrentIndex(0)
            self.ext_edit.clear()
            self.has_note_chk.setChecked(False)
        finally:
            self.query_edit.blockSignals(False)
            self.ext_edit.blockSignals(False)
            self.status_combo.blockSignals(False)
            self.tag_combo.blockSignals(False)
            self.group_combo.blockSignals(False)
            self.has_note_chk.blockSignals(False)
        self._update_more_filters_label()
        self.run_search()
        self.query_edit.setFocus()

    def run_search(self) -> None:
        self._search_timer.stop()
        self._update_more_filters_label()
        results = self.store.search_files(
            self.query_edit.text(),
            status=str(self.status_combo.currentData() or ""),
            tag=str(self.tag_combo.currentData() or ""),
            ext=self.ext_edit.text(),
            group_id=str(self.group_combo.currentData() or ""),
            has_note=self.has_note_chk.isChecked(),
        )
        self.count_label.setText(f"{len(results)} result(s)")
        if len(results) == 0:
            if self._has_any_active_filter():
                self.empty_hint.setText("No files match your search / filters.")
                self.clear_filters_btn.setVisible(True)
            else:
                self.empty_hint.setText("No labeled files yet. Label a file in the Files tab first.")
                self.clear_filters_btn.setVisible(False)
            self.empty_state.setVisible(True)
        else:
            self.empty_state.setVisible(False)

        # Batch N+1 @ref lookups into one single DB query across all rows
        all_ref_ids: list[str] = []
        seen_refs: set[str] = set()
        for rec in results:
            for rid in extract_ref_ids(rec.get("note") or ""):
                if rid not in seen_refs:
                    seen_refs.add(rid)
                    all_ref_ids.append(rid)
        lookup = self.store.get_note_name_lookup(all_ref_ids) if all_ref_ids else {}

        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        try:
            self.table.setRowCount(len(results))
            for r, rec in enumerate(results):
                resolved_path = str(rec.get("resolved_path") or "")
                name_item = QTableWidgetItem(rec["name"])
                name_item.setData(Qt.ItemDataRole.UserRole, rec["id"])
                name_item.setData(_ROLE_PATH, resolved_path)
                name_item.setToolTip(rec.get("rel_path") or resolved_path)
                self.table.setItem(r, 0, name_item)
                self.table.setItem(r, 1, QTableWidgetItem(rec.get("client_brand") or ""))
                st_key = str(rec.get("status") or "unlabeled")
                st_item = _StatusTableItem("")
                st_item.setData(Qt.ItemDataRole.UserRole, st_key)
                st_item.setData(_ROLE_STATUS_RANK, _STATUS_SORT_ORDER.get(st_key, 0))
                st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                st_item.setIcon(status_shape_icon(st_key, size=14))
                st_item.setToolTip(status_tooltip(st_key))
                self.table.setItem(r, 2, st_item)
                self.table.setItem(r, 3, QTableWidgetItem(rec.get("production_type") or ""))
                self.table.setItem(r, 4, QTableWidgetItem(rec.get("style_tags_raw") or ""))
                note_raw = rec.get("note") or ""
                snip = note_plain_display(note_raw, lookup).replace("\n", " ")
                if len(snip) > 90:
                    snip = snip[:90] + "…"
                self.table.setItem(r, 5, QTableWidgetItem(snip))
        finally:
            self.table.setSortingEnabled(was_sorting)

    def _selected_row_info(self, row: int | None = None) -> tuple[str, str]:
        if row is None:
            row = self.table.currentRow()
        if row < 0 or row >= self.table.rowCount():
            return "", ""
        first = self.table.item(row, 0)
        if first is None:
            return "", ""
        fid = str(first.data(Qt.ItemDataRole.UserRole) or "")
        path_str = str(first.data(_ROLE_PATH) or "")
        return fid, path_str

    def copy_selected_path(self) -> bool:
        _fid, path_str = self._selected_row_info()
        if not path_str:
            return False
        QApplication.clipboard().setText(path_str)
        self.status_message.emit(f"Copied path: {Path(path_str).name}")
        return True

    def _reveal_in_explorer_path(self, path_str: str) -> None:
        if not path_str:
            return
        p = Path(path_str)
        ok, err = reveal_in_windows_explorer(p)
        if not ok and err:
            self.status_message.emit(f"Could not open Explorer: {err}")

    def build_context_menu(self, row: int | None = None) -> QMenu:
        menu = QMenu(self)
        fid, path_str = self._selected_row_info(row)
        has_row = bool(fid)
        exists = False
        if path_str:
            try:
                exists = Path(path_str).exists()
            except OSError:
                exists = False
        ic_col = self._colors["text"]
        ws_name = self._workspace_name_getter() or "Workspace"

        a_open = menu.addAction(lucide_icon("external-link", color=ic_col, size=14), "Open\tEnter")
        a_open.setEnabled(has_row)
        a_open.triggered.connect(lambda _c=False, f=fid: self.open_file_requested.emit(f) if f else None)

        a_rev = menu.addAction(lucide_icon("search", color=ic_col, size=14), "Reveal in Labelit Browser")
        a_rev.setEnabled(exists)
        a_rev.triggered.connect(lambda _c=False, ps=path_str: self.reveal_in_browser_requested.emit(ps))

        a_ws = menu.addAction(lucide_icon("plus", color=ic_col, size=14), f"Add to {ws_name}")
        a_ws.setEnabled(exists)
        a_ws.triggered.connect(lambda _c=False, ps=path_str: self.add_to_workspace_requested.emit(ps))

        menu.addSeparator()
        a_cp = menu.addAction(lucide_icon("copy", color=ic_col, size=14), "Copy Path\tCtrl+Shift+C")
        a_cp.setEnabled(bool(path_str))
        a_cp.triggered.connect(lambda _c=False, ps=path_str: (QApplication.clipboard().setText(ps), self.status_message.emit(f"Copied path: {Path(ps).name}")))

        a_win = menu.addAction(lucide_icon("folder-open", color=ic_col, size=14), "Reveal in Windows Explorer")
        a_win.setEnabled(exists)
        a_win.triggered.connect(lambda _c=False, ps=path_str: self._reveal_in_explorer_path(ps))
        return menu

    def _on_context_menu_requested(self, pos: QPoint) -> None:
        item = self.table.itemAt(pos)
        if item is not None:
            self.table.selectRow(item.row())
            row = item.row()
        else:
            row = self.table.currentRow()
        if row < 0:
            return
        self.build_context_menu(row).exec(self.table.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            mods = event.modifiers()
            if key == Qt.Key.Key_F and (mods & Qt.KeyboardModifier.ControlModifier) and not (
                mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
            ):
                self.focus_query()
                return True
            if obj is self.query_edit and key == Qt.Key.Key_Down and self.table.rowCount() > 0:
                self.table.setFocus()
                self.table.selectRow(0)
                return True
            if key == Qt.Key.Key_Escape and obj in (self.query_edit, self.ext_edit, self.table):
                if self._has_any_active_filter():
                    self.reset_filters()
                    return True
            if obj is self.table:
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.table.currentRow() >= 0:
                    fid, _ps = self._selected_row_info()
                    if fid:
                        self.open_file_requested.emit(fid)
                        return True
                if key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and bool(mods & Qt.KeyboardModifier.ShiftModifier)):
                    row = self.table.currentRow()
                    if row >= 0:
                        rect = self.table.visualRect(self.table.model().index(row, 0))
                        self.build_context_menu(row).exec(self.table.viewport().mapToGlobal(rect.bottomLeft()))
                        return True
                if key == Qt.Key.Key_C and bool(mods & Qt.KeyboardModifier.ControlModifier) and bool(
                    mods & Qt.KeyboardModifier.ShiftModifier
                ):
                    if self.copy_selected_path():
                        return True
        return super().eventFilter(obj, event)

    def _on_open_row(self, item: QTableWidgetItem) -> None:
        first = self.table.item(item.row(), 0)
        if first:
            fid = first.data(Qt.ItemDataRole.UserRole)
            if fid:
                self.open_file_requested.emit(str(fid))
