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
from app.ui.visuals import status_shape_icon, status_tooltip
from app.ui.widgets import CollapsibleSection


class SearchPane(QWidget):
    """Search across filenames, brands, tags, notes, and jobs/groups."""

    open_file_requested = Signal(str)  # file_id

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._build_ui()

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

        search_btn = QPushButton()
        search_btn.setObjectName("iconBtn")
        search_btn.setIcon(lucide_icon("search", size=14))
        search_btn.setFixedSize(26, 26)
        search_btn.setToolTip("Search all labeled files (Enter)")
        search_btn.clicked.connect(self.run_search)
        reset_btn = QPushButton()
        reset_btn.setObjectName("iconBtn")
        reset_btn.setIcon(lucide_icon("x", size=14))
        reset_btn.setFixedSize(26, 26)
        reset_btn.setToolTip("Clear search and filters")
        reset_btn.clicked.connect(self.reset_filters)
        row1.addWidget(self.query_edit, 1)
        row1.addWidget(self.status_combo)
        row1.addWidget(search_btn)
        row1.addWidget(reset_btn)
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

        self.empty_hint = QLabel(
            "No matching files yet. Label a file in the Files tab first, or clear the filters above."
        )
        self.empty_hint.setObjectName("mutedLabel")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setVisible(False)
        layout.addWidget(self.empty_hint)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["File", "Brand", "", "Production", "Tags", "Note"])
        shdr = self.table.horizontalHeaderItem(2)
        if shdr is not None:
            shdr.setIcon(lucide_icon("circle-check", size=13, color="#8B8B8B"))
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

    def reset_filters(self) -> None:
        self.query_edit.clear()
        self.status_combo.setCurrentIndex(0)
        self.tag_combo.setCurrentIndex(0)
        self.group_combo.setCurrentIndex(0)
        self.ext_edit.clear()
        self.has_note_chk.setChecked(False)
        self.run_search()

    def run_search(self) -> None:
        results = self.store.search_files(
            self.query_edit.text(),
            status=str(self.status_combo.currentData() or ""),
            tag=str(self.tag_combo.currentData() or ""),
            ext=self.ext_edit.text(),
            group_id=str(self.group_combo.currentData() or ""),
            has_note=self.has_note_chk.isChecked(),
        )
        self.count_label.setText(f"{len(results)} result(s)")
        self.empty_hint.setVisible(len(results) == 0)
        self.table.setRowCount(len(results))
        for r, rec in enumerate(results):
            name_item = QTableWidgetItem(rec["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, rec["id"])
            name_item.setToolTip(rec.get("rel_path") or "")
            self.table.setItem(r, 0, name_item)
            self.table.setItem(r, 1, QTableWidgetItem(rec.get("client_brand") or ""))
            st_key = str(rec.get("status") or "unlabeled")
            st_item = QTableWidgetItem("")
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
