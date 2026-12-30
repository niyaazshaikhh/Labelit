"""Settings, Backup/Restore, and Editable Element Types dialogs."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
)

from app.config import AppConfig
from app.db.store import DataStore
from app.services.backup import create_backup, list_backups, verify_backup_dir
from app.services.filesystem import format_size
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
from app.ui.dialog_base import (
    StyledDialog,
    ask_confirm,
    ask_text,
    field_label,
    make_action_button,
    make_section,
    show_error,
    show_info,
    show_warning,
)
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors


class ElementTypesDialog(StyledDialog):
    """Manage the user-editable element_type list shared by objects and annotations."""

    def __init__(self, store: DataStore, parent=None):
        super().__init__(
            "Element Types",
            "Shared vocabulary for CDR objects and screenshot marks",
            "tag",
            parent=parent,
        )
        self.store = store

        sec, sl = make_section("list", "Types")
        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        self.list_widget.currentItemChanged.connect(lambda _c, _p: self._update_button_states())
        self.list_widget.itemSelectionChanged.connect(self._update_button_states)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self._rename_type())
        self.list_widget.installEventFilter(self)
        sl.addWidget(self.list_widget, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("New element type (e.g. weave badge)…")
        self.new_edit.textChanged.connect(lambda _t: self._update_button_states())
        self.new_edit.returnPressed.connect(self._add_type)
        self.new_edit.installEventFilter(self)
        self.add_btn = make_action_button("Add", "plus", primary=True)
        self.add_btn.clicked.connect(self._add_type)
        add_row.addWidget(self.new_edit, 1)
        add_row.addWidget(self.add_btn)
        sl.addLayout(add_row)
        self.body_layout.addWidget(sec, 1)

        self.rename_btn = make_action_button("Rename", "pencil", tooltip="Rename selected element type (F2 or double-click)")
        self.rename_btn.clicked.connect(self._rename_type)
        self.delete_btn = make_action_button("Delete", "trash", tooltip="Delete selected element type (Delete)")
        self.delete_btn.clicked.connect(self._delete_type)
        close_btn = make_action_button("Close", "check", primary=True, default=True)
        close_btn.clicked.connect(self.accept)
        self.set_footer_hint("Double-click or F2 to rename · Del to delete", "keyboard")
        self.footer_layout.addStretch(1)
        self.footer_layout.addWidget(self.rename_btn)
        self.footer_layout.addWidget(self.delete_btn)
        self.footer_layout.addWidget(close_btn)
        self.set_preferred_size(520, 520)

        self._reload()

    def _selected_type_item(self) -> QListWidgetItem | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        if not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return None
        if item.data(Qt.ItemDataRole.UserRole) is None:
            return None
        return item

    def _update_button_states(self) -> None:
        has_real = self._selected_type_item() is not None
        self.rename_btn.setEnabled(has_real)
        self.delete_btn.setEnabled(has_real)
        self.add_btn.setEnabled(bool(self.new_edit.text().strip()))

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress:
            if obj is self.new_edit:
                return super().eventFilter(obj, event)
            if obj is self.list_widget:
                key = event.key()
                if key == Qt.Key.Key_F2:
                    self._rename_type()
                    return True
                if key == Qt.Key.Key_Delete:
                    self._delete_type()
                    return True
        return super().eventFilter(obj, event)

    def _reload(self) -> None:
        self.list_widget.clear()
        rows = self.store.list_element_types(active_only=False)
        if not rows:
            empty = QListWidgetItem("No element types yet — add one below")
            empty.setFlags(empty.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
            empty.setData(Qt.ItemDataRole.UserRole, None)
            self.list_widget.addItem(empty)
        else:
            for row in rows:
                item = QListWidgetItem(lucide_icon("tag", size=12), row["name"])
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                self.list_widget.addItem(item)
        self._update_button_states()

    def _add_type(self) -> None:
        name = self.new_edit.text().strip()
        if not name:
            return
        try:
            self.store.add_element_type(name)
            self.new_edit.clear()
            self._reload()
        except Exception as exc:
            show_warning(self, "Could Not Add", str(exc))

    def _rename_type(self) -> None:
        item = self._selected_type_item()
        if item is None:
            return
        type_id = int(item.data(Qt.ItemDataRole.UserRole))
        new_name, ok = ask_text(
            self, "Rename Element Type", "New name", text=item.text(), icon_name="pencil", confirm_text="Rename"
        )
        if not ok or not new_name.strip():
            return
        try:
            self.store.rename_element_type(type_id, new_name.strip())
            self._reload()
        except Exception as exc:
            show_warning(self, "Could Not Rename", str(exc))

    def _delete_type(self) -> None:
        item = self._selected_type_item()
        if item is None:
            return
        if not ask_confirm(
            self,
            "Delete Element Type",
            f"Delete '{item.text()}' from the element type list?",
            confirm_text="Delete",
            danger=True,
        ):
            return
        type_id = int(item.data(Qt.ItemDataRole.UserRole))
        self.store.delete_element_type(type_id)
        self._reload()


class SettingsBackupDialog(StyledDialog):
    """Configure library root, backup folder, retention, manual backup & restore."""

    def __init__(
        self,
        config: AppConfig,
        data_paths: dict[str, Path],
        on_restore_callback,
        parent=None,
    ):
        super().__init__(
            "Settings & Backups",
            "Appearance, folders, and verified offline backups",
            "settings",
            parent=parent,
            scrollable_body=True,
        )
        self.config = config
        self.data_paths = data_paths
        self.on_restore_callback = on_restore_callback
        self._net_roots: set[str] = {os.path.normcase(r) for r in get_network_drive_roots()}
        self._bk_refresh_timer = QTimer(self)
        self._bk_refresh_timer.setSingleShot(True)
        self._bk_refresh_timer.setInterval(250)
        self._bk_refresh_timer.timeout.connect(self._reload_backups)

        # Section 1: Appearance & Navigation
        sec_app, app_l = make_section("palette", "Appearance & Navigation")
        f_app = QFormLayout()
        f_app.setHorizontalSpacing(14)
        f_app.setVerticalSpacing(10)
        f_app.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.theme_combo = QComboBox()
        self.theme_combo.setMinimumWidth(240)
        self.theme_combo.addItem("Dark Modern (default)", "dark_modern")
        self.theme_combo.addItem("Follow system", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(config.theme or "dark_modern")))
        f_app.addRow(field_label("sun-moon", "Theme"), self.theme_combo)

        self.anim_combo = QComboBox()
        self.anim_combo.setMinimumWidth(240)
        self.anim_combo.addItem("Follow Windows (default)", "system")
        self.anim_combo.addItem("On", "on")
        self.anim_combo.addItem("Reduced", "reduced")
        self.anim_combo.addItem("Off", "off")
        self.anim_combo.setCurrentIndex(
            max(0, self.anim_combo.findData(getattr(config, "animation_mode", "system") or "system"))
        )
        self.anim_combo.setToolTip("Keep transitions quick (100–200 ms), or reduce/turn them off")
        f_app.addRow(field_label("sliders-horizontal", "Animations", "100–200 ms calm transitions, or Off"), self.anim_combo)

        self.swipe_chk = QCheckBox("Two-finger trackpad swipe for Back / Forward")
        self.swipe_chk.setToolTip("Automatically paused while scrolling sideways, typing, or drawing")
        self.swipe_chk.setChecked(bool(getattr(config, "trackpad_swipe_nav", True)))
        f_app.addRow("", self.swipe_chk)
        app_l.addLayout(f_app)
        self.body_layout.addWidget(sec_app)

        # Section 2: Folders & Auto-Backup
        sec_dir, dir_l = make_section("folder", "Folders & Auto-Backup")
        f_dir = QFormLayout()
        f_dir.setHorizontalSpacing(14)
        f_dir.setVerticalSpacing(10)
        f_dir.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        root_row = QHBoxLayout()
        root_row.setSpacing(6)
        self.lib_root_edit = QLineEdit(config.library_root)
        lib_browse = make_action_button("Browse…", "folder-open", tooltip="Choose library root folder")
        lib_browse.clicked.connect(lambda: self._browse_dir(self.lib_root_edit))
        root_row.addWidget(self.lib_root_edit, 1)
        root_row.addWidget(lib_browse)
        f_dir.addRow(field_label("folder-open", "Library root", "Base folder for relative file paths"), root_row)

        self.lib_root_error_lbl = QLabel("")
        self.lib_root_error_lbl.setObjectName("dlgDanger")
        self.lib_root_error_lbl.setWordWrap(True)
        self.lib_root_error_lbl.setVisible(False)
        f_dir.addRow("", self.lib_root_error_lbl)

        bk_row = QHBoxLayout()
        bk_row.setSpacing(6)
        self.backup_dir_edit = QLineEdit(config.backup_dir)
        bk_browse = make_action_button("Browse…", "folder-open", tooltip="Choose backup folder")
        bk_browse.clicked.connect(lambda: self._browse_dir(self.backup_dir_edit))
        bk_row.addWidget(self.backup_dir_edit, 1)
        bk_row.addWidget(bk_browse)
        f_dir.addRow(field_label("database-backup", "Backup folder", "Folder where DB + media backups are stored"), bk_row)

        self.backup_dir_error_lbl = QLabel("")
        self.backup_dir_error_lbl.setObjectName("dlgDanger")
        self.backup_dir_error_lbl.setWordWrap(True)
        self.backup_dir_error_lbl.setVisible(False)
        f_dir.addRow("", self.backup_dir_error_lbl)

        ret_row = QHBoxLayout()
        ret_row.setSpacing(8)
        self.retention_spin = QSpinBox()
        self.retention_spin.setRange(1, 100)
        self.retention_spin.setPrefix("Keep ")
        self.retention_spin.setSuffix(" latest")
        self.retention_spin.setValue(int(config.backup_retention))
        self.daily_days_spin = QSpinBox()
        self.daily_days_spin.setRange(0, 365)
        self.daily_days_spin.setPrefix("1/day for ")
        self.daily_days_spin.setSuffix(" d")
        self.daily_days_spin.setValue(int(config.backup_daily_days))
        ret_row.addWidget(self.retention_spin)
        ret_row.addWidget(self.daily_days_spin)
        ret_row.addStretch(1)
        f_dir.addRow(field_label("clock", "Retention"), ret_row)
        ret_hint = QLabel("Keeps your newest backups plus one daily snapshot for the chosen number of days.")
        ret_hint.setObjectName("dlgMuted")
        ret_hint.setWordWrap(True)
        f_dir.addRow("", ret_hint)

        self.auto_backup_chk = QCheckBox("Back up DB + media automatically when closing")
        self.auto_backup_chk.setChecked(config.auto_backup_on_close)
        f_dir.addRow("", self.auto_backup_chk)
        dir_l.addLayout(f_dir)
        self.body_layout.addWidget(sec_dir)

        # Section 3: Available Backups
        sec_bk, bk_l = make_section("database-backup", "Available Backups")
        self.backup_list = QListWidget()
        self.backup_list.setAlternatingRowColors(True)
        self.backup_list.setMinimumHeight(96)
        self.backup_list.currentItemChanged.connect(lambda _c, _p: self._update_backup_button_states())
        self.backup_list.itemSelectionChanged.connect(self._update_backup_button_states)
        bk_l.addWidget(self.backup_list)

        bk_actions = QHBoxLayout()
        bk_actions.setSpacing(6)
        self.now_btn = make_action_button("Backup Now", "save", tooltip="Create a verified backup now")
        self.now_btn.clicked.connect(self._backup_now)
        self.refresh_backups_btn = make_action_button(
            "Refresh", "rotate-ccw", tooltip="Scan backup folder (including network paths)"
        )
        self.refresh_backups_btn.clicked.connect(lambda: self._reload_backups(force_network=True))
        self.verify_btn = make_action_button("Verify", "circle-check", tooltip="Verify the selected backup")
        self.verify_btn.clicked.connect(self._verify_selected)
        self.restore_btn = make_action_button("Restore…", "rotate-ccw", tooltip="Restore the selected backup")
        self.restore_btn.clicked.connect(self._restore_selected)
        bk_actions.addWidget(self.now_btn)
        bk_actions.addWidget(self.refresh_backups_btn)
        bk_actions.addWidget(self.verify_btn)
        bk_actions.addWidget(self.restore_btn)
        bk_actions.addStretch(1)
        bk_l.addLayout(bk_actions)
        self.body_layout.addWidget(sec_bk)

        self.set_footer_hint(f"Live DB: {data_paths['db_path'].name}", "lock")
        self.footer_layout.addStretch(1)
        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_action_button("Save Settings", "check", primary=True, default=True)
        save_btn.clicked.connect(self._save_and_accept)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(save_btn)
        self.set_preferred_size(700, 760)

        self.lib_root_edit.textChanged.connect(
            lambda _t: self._set_field_error(self.lib_root_edit, self.lib_root_error_lbl, "")
        )
        self.backup_dir_edit.textChanged.connect(self._on_backup_dir_changed)

        self._reload_backups()

    def _palette_colors(self) -> dict[str, str]:
        is_light = self.palette().window().color().lightness() >= 128
        return theme_colors("light" if is_light else "dark")

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "backup_list"):
            self._recolor_backup_icons()

    def _recolor_backup_icons(self) -> None:
        c = self._palette_colors()
        for i in range(self.backup_list.count()):
            it = self.backup_list.item(i)
            if it is None or it.data(Qt.ItemDataRole.UserRole) is None:
                continue
            valid = bool(it.data(Qt.ItemDataRole.UserRole + 1))
            ic_name = "circle-check" if valid else "x"
            ic_col = c["saved_fg"] if valid else c["dlg_danger"]
            it.setIcon(lucide_icon(ic_name, size=13, color=ic_col))

    def _set_field_error(self, edit: QLineEdit, lbl: QLabel, msg: str) -> None:
        c = self._palette_colors()
        if msg:
            lbl.setText(msg)
            lbl.setStyleSheet(f"color: {c['dlg_danger']}; font-size: 8pt; font-weight: 600;")
            lbl.setVisible(True)
            edit.setStyleSheet(f"border: 1px solid {c['dlg_danger']};")
        else:
            lbl.setText("")
            lbl.setVisible(False)
            edit.setStyleSheet("")

    def _on_backup_dir_changed(self, _text: str) -> None:
        self._set_field_error(self.backup_dir_edit, self.backup_dir_error_lbl, "")
        self._bk_refresh_timer.start()

    def _selected_backup_path(self) -> Path | None:
        item = self.backup_list.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return None
        val = item.data(Qt.ItemDataRole.UserRole)
        return Path(str(val)) if val else None

    def _update_backup_button_states(self) -> None:
        has_bk = self._selected_backup_path() is not None
        self.verify_btn.setEnabled(has_bk)
        self.restore_btn.setEnabled(has_bk)

    def _add_placeholder_row(self, text: str) -> None:
        empty = QListWidgetItem(text)
        empty.setFlags(empty.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
        empty.setData(Qt.ItemDataRole.UserRole, None)
        self.backup_list.addItem(empty)

    def _browse_dir(self, target_edit: QLineEdit) -> None:
        start = target_edit.text().strip() or str(Path.home())
        if is_network_or_unc_path(start, self._net_roots):
            start = str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder", start)
        if chosen:
            target_edit.setText(chosen)
            if target_edit is self.backup_dir_edit:
                self._bk_refresh_timer.stop()
                self._reload_backups()

    def _reload_backups(self, *, force_network: bool = False) -> None:
        self._bk_refresh_timer.stop()
        self.backup_list.clear()
        raw = self.backup_dir_edit.text().strip()
        if not raw:
            self._add_placeholder_row("No backups found in this folder")
            self._update_backup_button_states()
            return
        if not force_network and is_network_or_unc_path(raw, self._net_roots):
            self._add_placeholder_row("Network backup folder — click Refresh to scan")
            self._update_backup_button_states()
            return
        c = self._palette_colors()
        try:
            backups = list_backups(Path(raw))
        except OSError:
            backups = []
        if not backups:
            self._add_placeholder_row("No backups found in this folder")
            self._update_backup_button_states()
            return
        for info in backups:
            valid = bool(info["valid"])
            ic_name = "circle-check" if valid else "x"
            ic_col = c["saved_fg"] if valid else c["dlg_danger"]
            text = (
                f"{info['name']}  ·  DB {format_size(info['db_size_bytes'])}  "
                f"·  {info['media_count']} media file(s)"
            )
            item = QListWidgetItem(lucide_icon(ic_name, size=13, color=ic_col), text)
            item.setData(Qt.ItemDataRole.UserRole, str(info["path"]))
            item.setData(Qt.ItemDataRole.UserRole + 1, valid)
            item.setToolTip(f"{info['path']}\nStatus: {'Valid' if valid else 'Invalid / Incomplete'}")
            self.backup_list.addItem(item)
        self._update_backup_button_states()

    def _backup_now(self) -> None:
        raw = self.backup_dir_edit.text().strip()
        if not raw:
            self._set_field_error(self.backup_dir_edit, self.backup_dir_error_lbl, "Backup folder cannot be empty.")
            self.backup_dir_edit.setFocus()
            return
        bk_root = Path(raw)
        err: Exception | None = None
        dest: Path | None = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            dest = create_backup(
                self.data_paths["db_path"],
                self.data_paths["media_dir"],
                bk_root,
                keep=self.retention_spin.value(),
                keep_daily_days=self.daily_days_spin.value(),
                label_suffix="manual",
            )
        except Exception as exc:
            err = exc
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            show_warning(self, "Backup Failed", str(err))
            return
        self._reload_backups(force_network=True)
        show_info(self, "Backup Complete", f"Verified backup saved:\n{dest}")

    def _verify_selected(self) -> None:
        folder = self._selected_backup_path()
        if folder is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg = verify_backup_dir(folder)
        finally:
            QApplication.restoreOverrideCursor()
        if ok:
            show_info(self, "Backup Verified", f"{folder.name}\n\n{msg}")
        else:
            show_warning(self, "Backup Invalid", f"{folder.name}\n\n{msg}")

    def _restore_selected(self) -> None:
        folder = self._selected_backup_path()
        if folder is None:
            return
        if not ask_confirm(
            self,
            "Restore Backup",
            f"Replace the live local database and media folder with:\n{folder.name}?\n\n"
            "Make a backup first if you have unsaved recent labels.",
            confirm_text="Restore",
            danger=True,
        ):
            return
        err: Exception | None = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.on_restore_callback(folder)
        except Exception as exc:
            err = exc
        finally:
            QApplication.restoreOverrideCursor()
        if err is not None:
            show_error(self, "Restore Failed", str(err))
            return
        show_info(self, "Restore Complete", f"Restored DB and media from:\n{folder.name}")

    def _save_and_accept(self) -> None:
        self._set_field_error(self.lib_root_edit, self.lib_root_error_lbl, "")
        self._set_field_error(self.backup_dir_edit, self.backup_dir_error_lbl, "")
        lib_raw = self.lib_root_edit.text().strip()
        bk_raw = self.backup_dir_edit.text().strip()
        ok = True
        if not lib_raw:
            self._set_field_error(self.lib_root_edit, self.lib_root_error_lbl, "Library root cannot be empty.")
            self.lib_root_edit.setFocus()
            ok = False
        if not bk_raw:
            self._set_field_error(self.backup_dir_edit, self.backup_dir_error_lbl, "Backup folder cannot be empty.")
            if ok:
                self.backup_dir_edit.setFocus()
            ok = False
        if not ok:
            return
        self._bk_refresh_timer.stop()
        self.config.theme = str(self.theme_combo.currentData() or "dark_modern")
        self.config.animation_mode = str(self.anim_combo.currentData() or "system")
        self.config.trackpad_swipe_nav = self.swipe_chk.isChecked()
        self.config.library_root = lib_raw
        self.config.backup_dir = bk_raw
        self.config.backup_retention = int(self.retention_spin.value())
        self.config.backup_daily_days = int(self.daily_days_spin.value())
        self.config.auto_backup_on_close = self.auto_backup_chk.isChecked()
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._bk_refresh_timer.stop()
        super().closeEvent(event)

    def reject(self) -> None:  # noqa: N802
        self._bk_refresh_timer.stop()
        super().reject()
