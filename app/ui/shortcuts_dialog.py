"""Searchable, editable Keyboard Shortcuts dialog with live conflict warnings and reset."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app.ui.dialog_base import StyledDialog, make_action_button
from app.ui.shortcuts import (
    DEFAULT_SHORTCUTS,
    SHORTCUT_BY_ID,
    ShortcutDef,
    effective_shortcut,
    find_shortcut_conflicts,
    normalize_key_seq,
)


class KeyboardShortcutsDialog(StyledDialog):
    """Lets the user search, edit, clear, check conflicts, and reset keyboard shortcuts."""

    def __init__(self, overrides: dict[str, str], parent: QWidget | None = None):
        super().__init__(
            "Keyboard Shortcuts",
            "Search, rebind, check conflicts, and reset app or editor shortcuts",
            "keyboard",
            parent=parent,
        )
        self._overrides: dict[str, str] = dict(overrides or {})
        self._seq_edits: dict[str, QKeySequenceEdit] = {}
        self._visible_defs: list[ShortcutDef] = list(DEFAULT_SHORTCUTS)

        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search actions, scope (app / editor / workflow), or keys…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._populate)
        top.addWidget(self.search_edit, 1)
        self.body_layout.addLayout(top)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Scope", "Action", "Shortcut", "Status / Default"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 185)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.body_layout.addWidget(self.table, 1)

        self.conflict_banner = QLabel("")
        self.conflict_banner.setObjectName("dlgDanger")
        self.conflict_banner.setWordWrap(True)
        self.conflict_banner.setVisible(False)
        self.body_layout.addWidget(self.conflict_banner)

        self.clear_btn = make_action_button("Clear", "x", tooltip="Remove shortcut for the selected row")
        self.clear_btn.clicked.connect(self._clear_selected)
        self.reset_one_btn = make_action_button("Reset", "rotate-ccw", tooltip="Reset selected shortcut")
        self.reset_one_btn.clicked.connect(self._reset_selected)
        self.reset_all_btn = make_action_button("Reset All", "rotate-ccw", tooltip="Reset every shortcut to default")
        self.reset_all_btn.clicked.connect(self._reset_all)
        self.footer_layout.addWidget(self.clear_btn)
        self.footer_layout.addWidget(self.reset_one_btn)
        self.footer_layout.addWidget(self.reset_all_btn)
        self.footer_layout.addStretch(1)

        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = make_action_button("Save Shortcuts", "check", primary=True, default=True)
        self.save_btn.clicked.connect(self.accept)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.save_btn)
        self.set_preferred_size(760, 560)

        self._populate("")

    def _populate(self, query: str) -> None:
        q = (query or "").strip().lower()
        self._visible_defs = []
        for sdef in DEFAULT_SHORTCUTS:
            eff = effective_shortcut(sdef.action_id, self._overrides)
            hay = f"{sdef.scope} {sdef.label} {eff} {sdef.default_key} {sdef.note}".lower()
            if q and not all(tok in hay for tok in q.split()):
                continue
            self._visible_defs.append(sdef)

        self._seq_edits.clear()
        self.table.setRowCount(len(self._visible_defs))
        for row, sdef in enumerate(self._visible_defs):
            scope_txt = {"editor": "Editor", "workflow": "Workflow"}.get(sdef.scope, "App")
            it_scope = QTableWidgetItem(scope_txt)
            it_scope.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_scope.setData(Qt.ItemDataRole.UserRole, sdef.action_id)
            self.table.setItem(row, 0, it_scope)

            it_lbl = QTableWidgetItem(sdef.label)
            it_lbl.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if sdef.note:
                it_lbl.setToolTip(sdef.note)
            self.table.setItem(row, 1, it_lbl)

            seq_edit = QKeySequenceEdit(QKeySequence(effective_shortcut(sdef.action_id, self._overrides)))
            seq_edit.setMaximumSequenceLength(1)
            seq_edit.setToolTip("Press a key combination to rebind")
            seq_edit.editingFinished.connect(
                lambda aid=sdef.action_id, ed=seq_edit: self._on_seq_changed(aid, ed)
            )
            self._seq_edits[sdef.action_id] = seq_edit
            self.table.setCellWidget(row, 2, seq_edit)

            it_status = QTableWidgetItem("")
            it_status.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(row, 3, it_status)
            self.table.setRowHeight(row, 30)

        self._refresh_conflict_status()

    def _on_seq_changed(self, action_id: str, editor: QKeySequenceEdit) -> None:
        raw = editor.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        norm = normalize_key_seq(raw)
        sdef = SHORTCUT_BY_ID[action_id]
        if norm == normalize_key_seq(sdef.default_key):
            self._overrides.pop(action_id, None)
        else:
            self._overrides[action_id] = norm
        self._refresh_conflict_status()

    def _refresh_conflict_status(self) -> None:
        any_conflicts: list[str] = []
        for row, sdef in enumerate(self._visible_defs):
            eff = effective_shortcut(sdef.action_id, self._overrides)
            confs = find_shortcut_conflicts(sdef.action_id, eff, self._overrides)
            it_status = self.table.item(row, 3)
            if it_status is None:
                continue
            if confs:
                names = ", ".join(c.label for c in confs)
                it_status.setText(f"⚠ Conflict with {names}")
                it_status.setForeground(QColor("#E06C75"))
                any_conflicts.append(f"{sdef.label} ({eff}) ↔ {names}")
            else:
                if sdef.action_id in self._overrides:
                    it_status.setText(f"Custom (default: {sdef.default_key})")
                    it_status.setForeground(QColor("#61AFEF"))
                else:
                    it_status.setText(sdef.note or f"Default: {sdef.default_key}")
                    it_status.setForeground(QColor("#8B8B8B"))

        if any_conflicts:
            self.conflict_banner.setText(
                f"⚠ {len(any_conflicts)} conflict(s) detected: " + "; ".join(any_conflicts[:3])
                + ("…" if len(any_conflicts) > 3 else "")
            )
            self.conflict_banner.setVisible(True)
        else:
            self.conflict_banner.setVisible(False)

    def _selected_action_id(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return str(it.data(Qt.ItemDataRole.UserRole)) if it is not None else None

    def _clear_selected(self) -> None:
        aid = self._selected_action_id()
        if not aid:
            return
        self._overrides[aid] = ""
        ed = self._seq_edits.get(aid)
        if ed is not None:
            ed.clear()
        self._refresh_conflict_status()

    def _reset_selected(self) -> None:
        aid = self._selected_action_id()
        if not aid:
            return
        self._overrides.pop(aid, None)
        sdef = SHORTCUT_BY_ID[aid]
        ed = self._seq_edits.get(aid)
        if ed is not None:
            ed.setKeySequence(QKeySequence(sdef.default_key))
        self._refresh_conflict_status()

    def _reset_all(self) -> None:
        self._overrides.clear()
        for aid, ed in self._seq_edits.items():
            ed.setKeySequence(QKeySequence(SHORTCUT_BY_ID[aid].default_key))
        self._refresh_conflict_status()

    def get_overrides(self) -> dict[str, str]:
        return dict(self._overrides)
