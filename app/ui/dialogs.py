"""Settings, Backup/Restore, and Editable Element Types dialogs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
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
        sl.addWidget(self.list_widget, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("New element type (e.g. weave badge)…")
        self.new_edit.returnPressed.connect(self._add_type)
        add_btn = make_action_button("Add", "plus", primary=True)
        add_btn.clicked.connect(self._add_type)
        add_row.addWidget(self.new_edit, 1)
        add_row.addWidget(add_btn)
        sl.addLayout(add_row)
        self.body_layout.addWidget(sec, 1)

        rename_btn = make_action_button("Rename", "pencil", tooltip="Rename selected element type")
        rename_btn.clicked.connect(self._rename_type)
        delete_btn = make_action_button("Delete", "trash", tooltip="Delete selected element type")
        delete_btn.clicked.connect(self._delete_type)
        close_btn = make_action_button("Close", "check", primary=True, default=True)
        close_btn.clicked.connect(self.accept)
        self.footer_layout.addWidget(rename_btn)
        self.footer_layout.addWidget(delete_btn)
        self.footer_layout.addStretch(1)
        self.footer_layout.addWidget(close_btn)
        self.set_preferred_size(460, 480)

        self._reload()

    def _reload(self) -> None:
        self.list_widget.clear()
        for row in self.store.list_element_types(active_only=False):
            item = QListWidgetItem(lucide_icon("tag", size=12), row["name"])
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            self.list_widget.addItem(item)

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
        item = self.list_widget.currentItem()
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
        item = self.list_widget.currentItem()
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

        # Section 1: Appearance & Navigation
        sec_app, app_l = make_section("palette", "Appearance & Navigation")
        f_app = QFormLayout()
        f_app.setSpacing(7)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Dark Modern (default)", "dark_modern")
        self.theme_combo.addItem("Follow system", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(config.theme or "dark_modern")))
        f_app.addRow(field_label("sun-moon", "Theme"), self.theme_combo)

        self.anim_combo = QComboBox()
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
        f_dir.setSpacing(7)

        root_row = QHBoxLayout()
        root_row.setSpacing(6)
        self.lib_root_edit = QLineEdit(config.library_root)
        lib_browse = make_action_button("Browse…", "folder-open", tooltip="Choose library root folder")
        lib_browse.clicked.connect(lambda: self._browse_dir(self.lib_root_edit))
        root_row.addWidget(self.lib_root_edit, 1)
        root_row.addWidget(lib_browse)
        f_dir.addRow(field_label("folder-open", "Library root", "Base folder for relative file paths"), root_row)

        bk_row = QHBoxLayout()
        bk_row.setSpacing(6)
        self.backup_dir_edit = QLineEdit(config.backup_dir)
        bk_browse = make_action_button("Browse…", "folder-open", tooltip="Choose backup folder")
        bk_browse.clicked.connect(lambda: self._browse_dir(self.backup_dir_edit))
        bk_row.addWidget(self.backup_dir_edit, 1)
        bk_row.addWidget(bk_browse)
        f_dir.addRow(field_label("database-backup", "Backup folder", "Folder where DB + media backups are stored"), bk_row)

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

        self.auto_backup_chk = QCheckBox("Back up DB + media automatically when closing")
        self.auto_backup_chk.setChecked(config.auto_backup_on_close)
        f_dir.addRow("", self.auto_backup_chk)
        dir_l.addLayout(f_dir)
        self.body_layout.addWidget(sec_dir)

        # Section 3: Available Backups
        sec_bk, bk_l = make_section("database-backup", "Available Backups")
        self.backup_list = QListWidget()
        self.backup_list.setMinimumHeight(110)
        bk_l.addWidget(self.backup_list)

        bk_actions = QHBoxLayout()
        bk_actions.setSpacing(6)
        now_btn = make_action_button("Backup Now", "save", tooltip="Create a verified backup now")
        now_btn.clicked.connect(self._backup_now)
        verify_btn = make_action_button("Verify", "circle-check", tooltip="Verify the selected backup")
        verify_btn.clicked.connect(self._verify_selected)
        restore_btn = make_action_button("Restore…", "rotate-ccw", tooltip="Restore the selected backup")
        restore_btn.clicked.connect(self._restore_selected)
        bk_actions.addWidget(now_btn)
        bk_actions.addWidget(verify_btn)
        bk_actions.addWidget(restore_btn)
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
        self.set_preferred_size(640, 700)

        self._reload_backups()

    def _browse_dir(self, target_edit: QLineEdit) -> None:
        start = target_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder", start)
        if chosen:
            target_edit.setText(chosen)

    def _reload_backups(self) -> None:
        self.backup_list.clear()
        bk_root = Path(self.backup_dir_edit.text().strip())
        for info in list_backups(bk_root):
            ic_name = "circle-check" if info["valid"] else "x"
            ic_col = "#73C991" if info["valid"] else "#C83E37"
            text = (
                f"{info['name']}  ·  DB {format_size(info['db_size_bytes'])}  "
                f"·  {info['media_count']} media file(s)"
            )
            item = QListWidgetItem(lucide_icon(ic_name, size=13, color=ic_col), text)
            item.setData(Qt.ItemDataRole.UserRole, str(info["path"]))
            self.backup_list.addItem(item)

    def _backup_now(self) -> None:
        bk_root = Path(self.backup_dir_edit.text().strip())
        try:
            dest = create_backup(
                self.data_paths["db_path"],
                self.data_paths["media_dir"],
                bk_root,
                keep=self.retention_spin.value(),
                keep_daily_days=self.daily_days_spin.value(),
                label_suffix="manual",
            )
            self._reload_backups()
            show_info(self, "Backup Complete", f"Verified backup saved:\n{dest}")
        except Exception as exc:
            show_warning(self, "Backup Failed", str(exc))

    def _verify_selected(self) -> None:
        item = self.backup_list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.ItemDataRole.UserRole))
        ok, msg = verify_backup_dir(folder)
        if ok:
            show_info(self, "Backup Verified", f"{folder.name}\n\n{msg}")
        else:
            show_warning(self, "Backup Invalid", f"{folder.name}\n\n{msg}")

    def _restore_selected(self) -> None:
        item = self.backup_list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.ItemDataRole.UserRole))
        if not ask_confirm(
            self,
            "Restore Backup",
            f"Replace the live local database and media folder with:\n{folder.name}?\n\n"
            "Make a backup first if you have unsaved recent labels.",
            confirm_text="Restore",
            danger=True,
        ):
            return
        try:
            self.on_restore_callback(folder)
            show_info(self, "Restore Complete", f"Restored DB and media from:\n{folder.name}")
        except Exception as exc:
            show_error(self, "Restore Failed", str(exc))

    def _save_and_accept(self) -> None:
        self.config.theme = str(self.theme_combo.currentData() or "dark_modern")
        self.config.animation_mode = str(self.anim_combo.currentData() or "system")
        self.config.trackpad_swipe_nav = self.swipe_chk.isChecked()
        self.config.library_root = self.lib_root_edit.text().strip() or self.config.library_root
        self.config.backup_dir = self.backup_dir_edit.text().strip() or self.config.backup_dir
        self.config.backup_retention = int(self.retention_spin.value())
        self.config.backup_daily_days = int(self.daily_days_spin.value())
        self.config.auto_backup_on_close = self.auto_backup_chk.isChecked()
        self.accept()
