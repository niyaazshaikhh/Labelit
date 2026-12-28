"""Edit Label Panel dialog: customize fields, types, dropdowns, statuses, element/link types & job steps."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.ui.icons import lucide_icon

_LIST_TABS = (
    ("status", "Statuses"),
    ("element_type", "Element Types"),
    ("link_type", "Link Types"),
    ("job_step", "Job Steps"),
)


class LabelEditorDialog(QDialog):
    """Customize the right-hand Labels panel fields and shared choice lists."""

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Edit Label Panel")
        self.resize(740, 520)
        self._loading = False
        self._selected_field_key: str = ""
        self._build_ui()
        self._reload_fields()
        self._reload_list_items()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_fields_tab(), "Fields")
        self.tabs.addTab(self._build_lists_tab(), "Lists && Choices")
        outer.addWidget(self.tabs, 1)

        bottom = QHBoxLayout()
        reset_btn = QPushButton("Reset to Default")
        reset_btn.setIcon(lucide_icon("rotate-ccw", size=14))
        reset_btn.setToolTip("Restore default field labels, order & visibility (keeps all saved data)")
        reset_btn.clicked.connect(self._reset_to_default)
        bottom.addWidget(reset_btn)
        bottom.addStretch()
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.accept)
        btns.accepted.connect(self.accept)
        bottom.addWidget(btns)
        outer.addLayout(bottom)

    def _build_fields_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(4)

        self.fields_list = QListWidget()
        self.fields_list.currentRowChanged.connect(self._on_field_selected)
        ll.addWidget(self.fields_list, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(3)
        add_btn = QPushButton("Add Field")
        add_btn.setIcon(lucide_icon("plus", size=14))
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_field)
        up_btn = QPushButton()
        up_btn.setObjectName("iconBtn")
        up_btn.setIcon(lucide_icon("arrow-up", size=14))
        up_btn.setToolTip("Move field up")
        up_btn.clicked.connect(lambda: self._move_field(-1))
        down_btn = QPushButton()
        down_btn.setObjectName("iconBtn")
        down_btn.setIcon(lucide_icon("arrow-down", size=14))
        down_btn.setToolTip("Move field down")
        down_btn.clicked.connect(lambda: self._move_field(1))
        del_btn = QPushButton("Delete")
        del_btn.setIcon(lucide_icon("trash", size=14))
        del_btn.clicked.connect(self._delete_field)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(up_btn)
        btn_row.addWidget(down_btn)
        btn_row.addWidget(del_btn)
        ll.addLayout(btn_row)
        split.addWidget(left)

        right = QWidget()
        rl = QFormLayout(right)
        rl.setContentsMargins(8, 2, 0, 0)
        rl.setSpacing(8)

        self.f_key_lbl = QLabel("")
        self.f_key_lbl.setObjectName("mutedLabel")
        rl.addRow("Field ID:", self.f_key_lbl)

        self.f_label_edit = QLineEdit()
        self.f_label_edit.setPlaceholderText("Display label…")
        rl.addRow("Label:", self.f_label_edit)

        self.f_type_combo = QComboBox()
        for key, lbl in self.store.FIELD_TYPES:
            self.f_type_combo.addItem(lbl, key)
        self.f_type_combo.currentIndexChanged.connect(self._toggle_options_box)
        rl.addRow("Type:", self.f_type_combo)

        self.f_visible_chk = QCheckBox("Show in Label panel")
        rl.addRow("", self.f_visible_chk)

        self.f_adv_chk = QCheckBox("Place under 'More fields'")
        rl.addRow("", self.f_adv_chk)

        self.f_placeholder_edit = QLineEdit()
        self.f_placeholder_edit.setPlaceholderText("e.g. Notebook")
        self.f_placeholder_edit.setToolTip("Example text shown inside the field when it is empty")
        rl.addRow("Example:", self.f_placeholder_edit)

        self.f_help_edit = QLineEdit()
        self.f_help_edit.setPlaceholderText("One plain sentence explaining this field…")
        self.f_help_edit.setToolTip("Shown when hovering the field's icon")
        rl.addRow("Explanation:", self.f_help_edit)

        self.f_opts_lbl = QLabel("Choices (one per line):")
        self.f_opts_edit = QPlainTextEdit()
        self.f_opts_edit.setMaximumHeight(130)
        self.f_opts_edit.setPlaceholderText("Option 1\nOption 2\nOption 3")
        rl.addRow(self.f_opts_lbl, self.f_opts_edit)

        save_btn = QPushButton("Save Field Changes")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save_current_field)
        rl.addRow("", save_btn)

        split.addWidget(right)
        split.setSizes([310, 390])
        lay.addWidget(split, 1)
        return tab

    def _build_lists_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(QLabel("List to edit:"))
        self.list_kind_combo = QComboBox()
        for key, lbl in _LIST_TABS:
            self.list_kind_combo.addItem(lbl, key)
        self.list_kind_combo.currentIndexChanged.connect(self._reload_list_items)
        top.addWidget(self.list_kind_combo, 1)
        lay.addLayout(top)

        self.choices_list = QListWidget()
        lay.addWidget(self.choices_list, 1)

        add_row = QHBoxLayout()
        self.new_choice_edit = QLineEdit()
        self.new_choice_edit.setPlaceholderText("New choice name…")
        self.new_choice_edit.returnPressed.connect(self._add_choice)
        add_btn = QPushButton("Add")
        add_btn.setIcon(lucide_icon("plus", size=14))
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_choice)
        add_row.addWidget(self.new_choice_edit, 1)
        add_row.addWidget(add_btn)
        lay.addLayout(add_row)

        act_row = QHBoxLayout()
        ren_btn = QPushButton("Rename")
        ren_btn.clicked.connect(self._rename_choice)
        hide_btn = QPushButton("Hide / Show")
        hide_btn.clicked.connect(self._toggle_choice_active)
        del_btn = QPushButton("Delete")
        del_btn.setIcon(lucide_icon("trash", size=14))
        del_btn.clicked.connect(self._delete_choice)
        act_row.addWidget(ren_btn)
        act_row.addWidget(hide_btn)
        act_row.addWidget(del_btn)
        act_row.addStretch()
        lay.addLayout(act_row)
        return tab

    # ---- Fields actions ----

    def _reload_fields(self, select_key: str = "") -> None:
        self._loading = True
        try:
            self.fields_list.clear()
            fields = self.store.list_label_fields(visible_only=False)
            target_row = 0
            for idx, f in enumerate(fields):
                vis_tag = "" if f["visible"] else "  [hidden]"
                kind_tag = "builtin" if f["is_builtin"] else f["field_type"]
                item = QListWidgetItem(f"{f['label']}  ({kind_tag}){vis_tag}")
                item.setData(Qt.ItemDataRole.UserRole, f["field_key"])
                self.fields_list.addItem(item)
                if f["field_key"] == (select_key or self._selected_field_key):
                    target_row = idx
            if self.fields_list.count() > 0:
                self.fields_list.setCurrentRow(target_row)
        finally:
            self._loading = False
        if self.fields_list.currentRow() >= 0:
            self._on_field_selected(self.fields_list.currentRow())

    def _on_field_selected(self, row: int) -> None:
        if row < 0:
            self._selected_field_key = ""
            return
        item = self.fields_list.item(row)
        key = str(item.data(Qt.ItemDataRole.UserRole))
        f = self.store.get_label_field(key)
        if not f:
            return
        self._selected_field_key = key
        self._loading = True
        try:
            self.f_key_lbl.setText(f"{key}  ({'built-in' if f['is_builtin'] else 'custom'})")
            self.f_label_edit.setText(f["label"])
            tidx = max(0, self.f_type_combo.findData(f["field_type"]))
            self.f_type_combo.setCurrentIndex(tidx)
            self.f_type_combo.setEnabled(not bool(f["is_builtin"]))
            self.f_visible_chk.setChecked(bool(f["visible"]))
            self.f_adv_chk.setChecked(bool(f["is_advanced"]))
            self.f_placeholder_edit.setText(str(f.get("placeholder") or ""))
            self.f_placeholder_edit.setCursorPosition(0)
            self.f_help_edit.setText(str(f.get("help_text") or ""))
            self.f_help_edit.setCursorPosition(0)
            self.f_opts_edit.setPlainText("\n".join(f.get("options") or []))
            self._toggle_options_box()
        finally:
            self._loading = False

    def _toggle_options_box(self) -> None:
        ftype = str(self.f_type_combo.currentData() or "")
        show = ftype in ("dropdown", "multi_select")
        self.f_opts_lbl.setVisible(show)
        self.f_opts_edit.setVisible(show)

    def _add_field(self) -> None:
        label, ok = QInputDialog.getText(self, "Add Custom Field", "Field label:")
        if not ok or not label.strip():
            return
        type_labels = [lbl for _, lbl in self.store.FIELD_TYPES]
        type_keys = [k for k, _ in self.store.FIELD_TYPES]
        choice, ok2 = QInputDialog.getItem(self, "Field Type", "Choose type:", type_labels, 0, False)
        if not ok2:
            return
        ftype = type_keys[type_labels.index(choice)]
        f = self.store.add_custom_label_field(label.strip(), ftype)
        self._reload_fields(select_key=f["field_key"])

    def _save_current_field(self) -> None:
        if not self._selected_field_key:
            return
        opts = [line.strip() for line in self.f_opts_edit.toPlainText().splitlines() if line.strip()]
        try:
            self.store.update_label_field(
                self._selected_field_key,
                label=self.f_label_edit.text(),
                field_type=str(self.f_type_combo.currentData()),
                options=opts,
                visible=self.f_visible_chk.isChecked(),
                is_advanced=self.f_adv_chk.isChecked(),
                placeholder=self.f_placeholder_edit.text(),
                help_text=self.f_help_edit.text(),
            )
            self._reload_fields(select_key=self._selected_field_key)
        except Exception as exc:
            QMessageBox.warning(self, "Could not save field", str(exc))

    def _move_field(self, delta: int) -> None:
        row = self.fields_list.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if new_row < 0 or new_row >= self.fields_list.count():
            return
        keys = [str(self.fields_list.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.fields_list.count())]
        keys[row], keys[new_row] = keys[new_row], keys[row]
        self.store.reorder_label_fields(keys)
        self._reload_fields(select_key=keys[new_row])

    def _delete_field(self) -> None:
        if not self._selected_field_key:
            return
        f = self.store.get_label_field(self._selected_field_key)
        if not f:
            return
        usage = self.store.count_label_field_usage(f["field_key"])
        if f["is_builtin"]:
            msg = QMessageBox(self)
            msg.setWindowTitle("Hide Built-in Field")
            msg.setText(
                f"'{f['label']}' is a built-in field ({usage} file(s) have data in it).\n\n"
                "Hide it from the Label panel instead? Your saved data stays safe."
            )
            hide_btn = msg.addButton("Hide Instead", QMessageBox.ButtonRole.AcceptRole)
            msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() is hide_btn:
                self.store.update_label_field(f["field_key"], visible=False)
                self._reload_fields(select_key=f["field_key"])
            return

        if usage > 0:
            msg = QMessageBox(self)
            msg.setWindowTitle("Field Is In Use")
            msg.setIcon(QMessageBox.Icon.Warning)
            msg.setText(
                f"'{f['label']}' is used by {usage} file(s).\n\n"
                "Do you want to hide it instead so you keep seeing it when needed?"
            )
            hide_btn = msg.addButton("Hide Instead", QMessageBox.ButtonRole.AcceptRole)
            del_btn = msg.addButton("Delete Field Definition", QMessageBox.ButtonRole.DestructiveRole)
            msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() is hide_btn:
                self.store.update_label_field(f["field_key"], visible=False)
                self._reload_fields(select_key=f["field_key"])
                return
            if msg.clickedButton() is not del_btn:
                return
        else:
            reply = QMessageBox.question(self, "Delete Field", f"Delete custom field '{f['label']}'?")
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.store.delete_label_field(f["field_key"])
        self._selected_field_key = ""
        self._reload_fields()

    # ---- Choice lists actions ----

    def _current_list_kind(self) -> str:
        return str(self.list_kind_combo.currentData() or "status")

    def _reload_list_items(self) -> None:
        self.choices_list.clear()
        kind = self._current_list_kind()
        for row in self.store.list_choice_items(kind, active_only=False):
            tag = "" if row["is_active"] else "  [hidden]"
            it = QListWidgetItem(f"{row['label']}{tag}")
            it.setData(Qt.ItemDataRole.UserRole, row)
            self.choices_list.addItem(it)

    def _add_choice(self) -> None:
        name = self.new_choice_edit.text().strip()
        if not name:
            return
        try:
            self.store.add_choice_item(self._current_list_kind(), name)
            self.new_choice_edit.clear()
            self._reload_list_items()
        except Exception as exc:
            QMessageBox.warning(self, "Could not add", str(exc))

    def _rename_choice(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        new_lbl, ok = QInputDialog.getText(self, "Rename Choice", "New name:", text=row["label"])
        if not ok or not new_lbl.strip():
            return
        try:
            self.store.update_choice_item(self._current_list_kind(), row["item_key"], label=new_lbl.strip())
            self._reload_list_items()
        except Exception as exc:
            QMessageBox.warning(self, "Could not rename", str(exc))

    def _toggle_choice_active(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        self.store.update_choice_item(
            self._current_list_kind(), row["item_key"], is_active=not bool(row["is_active"])
        )
        self._reload_list_items()

    def _delete_choice(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        kind = self._current_list_kind()
        usage = self.store.count_choice_usage(kind, row["item_key"], row["label"])
        if usage > 0:
            msg = QMessageBox(self)
            msg.setWindowTitle("Choice Is In Use")
            msg.setIcon(QMessageBox.Icon.Warning)
            msg.setText(
                f"'{row['label']}' is currently used {usage} time(s).\n\n"
                "Hide it instead so existing labels stay intact?"
            )
            hide_btn = msg.addButton("Hide Instead", QMessageBox.ButtonRole.AcceptRole)
            del_btn = msg.addButton("Delete Anyway", QMessageBox.ButtonRole.DestructiveRole)
            msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() is hide_btn:
                self.store.update_choice_item(kind, row["item_key"], is_active=False)
                self._reload_list_items()
                return
            if msg.clickedButton() is not del_btn:
                return
        else:
            reply = QMessageBox.question(self, "Delete Choice", f"Delete '{row['label']}'?")
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.store.delete_choice_item(kind, row["item_key"])
        self._reload_list_items()

    def _reset_to_default(self) -> None:
        reply = QMessageBox.question(
            self,
            "Reset Label Panel to Default",
            "Restore default field labels, order, visibility, and built-in lists?\n\n"
            "Your saved labels and custom field data will NOT be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.store.reset_label_schema_to_default()
        self._reload_fields()
        self._reload_list_items()
