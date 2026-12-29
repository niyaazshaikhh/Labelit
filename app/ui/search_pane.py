"""Global FTS5 search & filter tab across all tracked files."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import extract_ref_ids, note_plain_display
from app.db.store import DataStore
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_icon, status_tooltip
from app.ui.widgets import CollapsibleSection


class SearchPane(QWidget):
    """Search across filenames, brands, tags, notes, and jobs/groups."""

    open_file_requested = Signal(str)  # file_id

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._build_ui()
        self.apply_theme("dark")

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
        self.query_edit.returnPressed.connect(self.run_search)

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
        self.ext_edit.textChanged.connect(self._update_more_filters_label)
        self.ext_edit.returnPressed.connect(self.run_search)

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
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._on_open_row)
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
        self.query_edit.clear()
        self.status_combo.setCurrentIndex(0)
        self.tag_combo.setCurrentIndex(0)
        self.group_combo.setCurrentIndex(0)
        self.ext_edit.clear()
        self.has_note_chk.setChecked(False)
        self._update_more_filters_label()
        self.run_search()

    def run_search(self) -> None:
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
        self.table.setRowCount(len(results))
        for r, rec in enumerate(results):
            name_item = QTableWidgetItem(rec["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, rec["id"])
            name_item.setToolTip(rec.get("rel_path") or "")
            self.table.setItem(r, 0, name_item)
            self.table.setItem(r, 1, QTableWidgetItem(rec.get("client_brand") or ""))
            st_key = str(rec.get("status") or "unlabeled")
            st_item = QTableWidgetItem("")
            st_item.setData(Qt.ItemDataRole.UserRole, st_key)
            st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            st_item.setIcon(status_shape_icon(st_key, size=14))
            st_item.setToolTip(status_tooltip(st_key))
            self.table.setItem(r, 2, st_item)
            self.table.setItem(r, 3, QTableWidgetItem(rec.get("production_type") or ""))
            self.table.setItem(r, 4, QTableWidgetItem(rec.get("style_tags_raw") or ""))
            note_raw = rec.get("note") or ""
            lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
            snip = note_plain_display(note_raw, lookup).replace("\n", " ")
            if len(snip) > 90:
                snip = snip[:90] + "…"
            self.table.setItem(r, 5, QTableWidgetItem(snip))

    def _on_open_row(self, item: QTableWidgetItem) -> None:
        first = self.table.item(item.row(), 0)
        if first:
            fid = first.data(Qt.ItemDataRole.UserRole)
            if fid:
                self.open_file_requested.emit(str(fid))
