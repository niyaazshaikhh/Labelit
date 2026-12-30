"""Searchable, editable Keyboard Shortcuts dialog with live conflict warnings and reset."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app.ui.dialog_base import StyledDialog, ask_confirm, make_action_button
from app.ui.shortcuts import (
    DEFAULT_SHORTCUTS,
    SHORTCUT_BY_ID,
    ShortcutDef,
    effective_shortcut,
    find_shortcut_conflicts,
    normalize_key_seq,
)
from app.ui.theme import theme_colors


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
        self._conflicts: list[str] = []
        self._scope_filter: str = "all"

        top = QHBoxLayout()
        top.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search actions, scopes, or keys…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._populate)
        self.search_edit.installEventFilter(self)
        top.addWidget(self.search_edit, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("dlgMuted")
        self.count_label.setMinimumWidth(84)
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.count_label)
        self.body_layout.addLayout(top)

        scope_row = QHBoxLayout()
        scope_row.setSpacing(6)
        self._scope_group = QButtonGroup(self)
        self._scope_group.setExclusive(True)
        self._scope_chips: dict[str, QPushButton] = {}
        for skey, slbl in (("all", "All"), ("app", "App"), ("editor", "Editor"), ("workflow", "Workflow")):
            chip = QPushButton(slbl)
            chip.setObjectName("dlgScopeChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setChecked(skey == "all")
            chip.clicked.connect(lambda _c=False, k=skey: self._set_scope_filter(k))
            self._scope_group.addButton(chip)
            self._scope_chips[skey] = chip
            scope_row.addWidget(chip)
        scope_row.addStretch(1)
        hint_inline = QLabel("Click a shortcut box and press keys to rebind")
        hint_inline.setObjectName("dlgMuted")
        scope_row.addWidget(hint_inline)
        self.body_layout.addLayout(scope_row)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Scope", "Action", "Shortcut", "Status / Description"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.table.currentCellChanged.connect(lambda *_args: self._update_row_button_states())
        self.table.itemSelectionChanged.connect(self._update_row_button_states)
        hdr = self.table.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr.setMinimumSectionSize(88)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 98)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 245)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 195)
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
        self.save_btn = make_action_button("Save Shortcuts", "check", primary=True, default=False)
        self.save_btn.setAutoDefault(False)
        self.save_btn.setDefault(False)
        self.save_btn.clicked.connect(self._on_save_clicked)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.save_btn)
        self.set_preferred_size(940, 620)

        self._populate("")

    def _set_scope_filter(self, scope: str) -> None:
        self._scope_filter = scope
        self._populate(self.search_edit.text())

    def _palette_colors(self) -> dict[str, str]:
        is_light = self.palette().window().color().lightness() >= 128
        return theme_colors("light" if is_light else "dark")

    def _focus_first_row(self) -> None:
        if not self._visible_defs or self.table.rowCount() <= 0:
            return
        self.table.setCurrentCell(0, 0)
        self.table.setFocus()
        self._update_row_button_states()

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj is self.search_edit:
            etype = event.type()
            key = event.key() if hasattr(event, "key") else None
            if etype == QEvent.Type.ShortcutOverride and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                event.accept()
                return True
            if etype == QEvent.Type.KeyPress and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down):
                self._focus_first_row()
                return True
        return super().eventFilter(obj, event)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "table"):
            self._refresh_conflict_status()

    def _update_row_button_states(self) -> None:
        has_real = self._selected_action_id() is not None
        self.clear_btn.setEnabled(has_real)
        self.reset_one_btn.setEnabled(has_real)

    def _populate(self, query: str) -> None:
        q = (query or "").strip().lower()
        tokens = q.split()
        self._visible_defs = []
        for sdef in DEFAULT_SHORTCUTS:
            if self._scope_filter != "all" and sdef.scope != self._scope_filter:
                continue
            eff = effective_shortcut(sdef.action_id, self._overrides)
            hay = f"{sdef.scope} {sdef.label} {eff} {sdef.default_key} {sdef.note}".lower()
            if tokens and not all(tok in hay for tok in tokens):
                continue
            self._visible_defs.append(sdef)

        self._seq_edits.clear()
        self.table.clearSpans()
        if not self._visible_defs:
            self.table.setRowCount(1)
            empty = QTableWidgetItem("No matching shortcuts")
            empty.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            empty.setData(Qt.ItemDataRole.UserRole, None)
            self.table.setItem(0, 0, empty)
            self.table.setSpan(0, 0, 1, 4)
            self.table.setRowHeight(0, 42)
            self.table.setCurrentCell(-1, -1)
            self.count_label.setText("0 matching")
            self._refresh_conflict_status()
            self._update_row_button_states()
            return

        self.table.setRowCount(len(self._visible_defs))
        for row, sdef in enumerate(self._visible_defs):
            scope_txt = {"editor": "Editor", "workflow": "Workflow"}.get(sdef.scope, "App")
            it_scope = QTableWidgetItem(scope_txt)
            it_scope.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_scope.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_scope.setData(Qt.ItemDataRole.UserRole, sdef.action_id)
            it_scope.setToolTip(f"Scope: {scope_txt}")
            self.table.setItem(row, 0, it_scope)

            it_lbl = QTableWidgetItem(sdef.label)
            it_lbl.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_lbl.setToolTip(f"{sdef.label}\n{sdef.note}" if sdef.note else sdef.label)
            self.table.setItem(row, 1, it_lbl)

            seq_wrap = QWidget()
            seq_wrap.setStyleSheet("background: transparent;")
            seq_lay = QHBoxLayout(seq_wrap)
            seq_lay.setContentsMargins(6, 5, 6, 5)
            seq_edit = QKeySequenceEdit(QKeySequence(effective_shortcut(sdef.action_id, self._overrides)))
            seq_edit.setMaximumSequenceLength(1)
            seq_edit.setFixedHeight(28)
            seq_edit.setToolTip("Click here and press a key combination to rebind")
            seq_edit.editingFinished.connect(
                lambda aid=sdef.action_id, ed=seq_edit: self._on_seq_changed(aid, ed)
            )
            seq_lay.addWidget(seq_edit)
            self._seq_edits[sdef.action_id] = seq_edit
            self.table.setCellWidget(row, 2, seq_wrap)

            it_status = QTableWidgetItem("")
            it_status.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(row, 3, it_status)
            self.table.setRowHeight(row, 40)

        n = len(self._visible_defs)
        self.count_label.setText(f"{n} shortcut{'s' if n != 1 else ''}")
        self._refresh_conflict_status()
        self._update_row_button_states()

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
        c = self._palette_colors()
        danger_col = QColor(c["dlg_danger"])
        custom_col = QColor(c["link_fg"])
        muted_col = QColor(c["muted"])

        # Compute full-set conflicts even when a search filter hides conflicting rows
        all_conflicts: list[str] = []
        for sdef in DEFAULT_SHORTCUTS:
            eff = effective_shortcut(sdef.action_id, self._overrides)
            confs = find_shortcut_conflicts(sdef.action_id, eff, self._overrides)
            if confs:
                names = ", ".join(cf.label for cf in confs)
                all_conflicts.append(f"{sdef.label} ({eff}) ↔ {names}")
        self._conflicts = all_conflicts

        for row, sdef in enumerate(self._visible_defs):
            eff = effective_shortcut(sdef.action_id, self._overrides)
            confs = find_shortcut_conflicts(sdef.action_id, eff, self._overrides)
            it_status = self.table.item(row, 3)
            if it_status is None:
                continue
            if confs:
                names = ", ".join(cf.label for cf in confs)
                txt = f"⚠ Conflict with {names}"
                it_status.setText(txt)
                it_status.setToolTip(txt)
                it_status.setForeground(danger_col)
            elif sdef.action_id in self._overrides:
                txt = f"Custom (default: {sdef.default_key})"
                it_status.setText(txt)
                it_status.setToolTip(txt)
                it_status.setForeground(custom_col)
            else:
                txt = sdef.note or f"Default: {sdef.default_key}"
                it_status.setText(txt)
                it_status.setToolTip(txt)
                it_status.setForeground(muted_col)

        if all_conflicts:
            self.conflict_banner.setText(
                f"⚠ {len(all_conflicts)} conflict(s) detected: " + "; ".join(all_conflicts[:3])
                + ("…" if len(all_conflicts) > 3 else "")
            )
            self.conflict_banner.setVisible(True)
        else:
            self.conflict_banner.setVisible(False)

    def _on_save_clicked(self) -> None:
        self._refresh_conflict_status()
        if self._conflicts:
            preview = "\n".join(f"• {msg}" for msg in self._conflicts[:6])
            if len(self._conflicts) > 6:
                preview += f"\n• … (+{len(self._conflicts) - 6} more)"
            if not ask_confirm(
                self,
                "Shortcut Conflicts Detected",
                f"{len(self._conflicts)} shortcut conflict(s) found:\n\n{preview}\n\n"
                "Save these shortcuts anyway?",
                confirm_text="Save Anyway",
                cancel_text="Go Back",
                danger=True,
            ):
                return
        self.accept()

    def _selected_action_id(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        if it is None:
            return None
        data = it.data(Qt.ItemDataRole.UserRole)
        return str(data) if data else None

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
