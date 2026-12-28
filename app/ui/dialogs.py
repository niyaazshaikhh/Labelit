"""Settings, Backup/Restore, and Editable Element Types dialogs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from app.config import AppConfig
from app.db.store import DataStore
from app.services.backup import create_backup, list_backups, restore_backup, verify_backup_dir
from app.services.filesystem import format_size


class ElementTypesDialog(QDialog):
    """Manage the user-editable element_type list shared by objects and annotations."""

    def __init__(self, store: DataStore, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Editable Element Types")
        self.resize(400, 420)

        layout = QVBoxLayout(self)
        hint = QLabel("Shared by CDR objects and screenshot marks.")
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget)

        add_row = QHBoxLayout()
        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("New element type (e.g. weave badge)...")
        self.new_edit.returnPressed.connect(self._add_type)
        add_btn = QPushButton("Add")
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_type)
        add_row.addWidget(self.new_edit)
        add_row.addWidget(add_btn)
        layout.addLayout(add_row)

        action_row = QHBoxLayout()
        rename_btn = QPushButton("Rename Selected")
        rename_btn.clicked.connect(self._rename_type)
        delete_btn = QPushButton("Delete Selected")
        delete_btn.clicked.connect(self._delete_type)
        action_row.addWidget(rename_btn)
        action_row.addWidget(delete_btn)
        action_row.addStretch()
        layout.addLayout(action_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self._reload()

    def _reload(self) -> None:
        self.list_widget.clear()
        for row in self.store.list_element_types(active_only=False):
            item = QListWidgetItem(row["name"])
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
            QMessageBox.warning(self, "Could not add", str(exc))

    def _rename_type(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            return
        type_id = int(item.data(Qt.ItemDataRole.UserRole))
        new_name, ok = QInputDialog.getText(
            self, "Rename Element Type", "New name:", text=item.text()
        )
        if not ok or not new_name.strip():
            return
        try:
            self.store.rename_element_type(type_id, new_name.strip())
            self._reload()
        except Exception as exc:
            QMessageBox.warning(self, "Could not rename", str(exc))

    def _delete_type(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            return
        reply = QMessageBox.question(
            self,
            "Delete Element Type",
            f"Delete '{item.text()}' from the list?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        type_id = int(item.data(Qt.ItemDataRole.UserRole))
        self.store.delete_element_type(type_id)
        self._reload()


class SettingsBackupDialog(QDialog):
    """Configure library root, backup folder, retention, manual backup & restore."""

    def __init__(
        self,
        config: AppConfig,
        data_paths: dict[str, Path],
        on_restore_callback,
        parent=None,
    ):
        super().__init__(parent)
        self.config = config
        self.data_paths = data_paths
        self.on_restore_callback = on_restore_callback
        self.setWindowTitle("Settings & Backups")
        self.resize(620, 480)

        layout = QVBoxLayout(self)

        form = QFormLayout()
        from PySide6.QtWidgets import QComboBox

        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Dark Modern (default)", "dark_modern")
        self.theme_combo.addItem("Follow system", "system")
        self.theme_combo.addItem("Light", "light")
        t_idx = max(0, self.theme_combo.findData(config.theme or "dark_modern"))
        self.theme_combo.setCurrentIndex(t_idx)
        form.addRow("Theme:", self.theme_combo)

        self.anim_combo = QComboBox()
        self.anim_combo.addItem("Follow Windows (default)", "system")
        self.anim_combo.addItem("On", "on")
        self.anim_combo.addItem("Reduced", "reduced")
        self.anim_combo.addItem("Off", "off")
        a_idx = max(0, self.anim_combo.findData(getattr(config, "animation_mode", "system") or "system"))
        self.anim_combo.setCurrentIndex(a_idx)
        self.anim_combo.setToolTip("Keep transitions quick and smooth (100–200 ms), or reduce/disable them")
        form.addRow("Animations:", self.anim_combo)

        self.swipe_chk = QCheckBox("Two-finger trackpad swipe for Back / Forward (guarded while scrolling/typing)")
        self.swipe_chk.setChecked(bool(getattr(config, "trackpad_swipe_nav", True)))
        form.addRow("", self.swipe_chk)

        # Library root
        root_row = QHBoxLayout()
        self.lib_root_edit = QLineEdit(config.library_root)
        lib_browse = QPushButton("Browse...")
        lib_browse.clicked.connect(lambda: self._browse_dir(self.lib_root_edit))
        root_row.addWidget(self.lib_root_edit)
        root_row.addWidget(lib_browse)
        form.addRow("Library root (relative path base):", root_row)

        # Backup dir
        bk_row = QHBoxLayout()
        self.backup_dir_edit = QLineEdit(config.backup_dir)
        bk_browse = QPushButton("Browse...")
        bk_browse.clicked.connect(lambda: self._browse_dir(self.backup_dir_edit))
        bk_row.addWidget(self.backup_dir_edit)
        bk_row.addWidget(bk_browse)
        form.addRow("Backup folder (DB + media):", bk_row)

        # Retention + auto toggle
        self.retention_spin = QSpinBox()
        self.retention_spin.setRange(1, 100)
        self.retention_spin.setValue(int(config.backup_retention))
        form.addRow("Latest backups to keep:", self.retention_spin)

        self.daily_days_spin = QSpinBox()
        self.daily_days_spin.setRange(0, 365)
        self.daily_days_spin.setValue(int(config.backup_daily_days))
        form.addRow("Plus 1 backup/day for (days):", self.daily_days_spin)

        self.auto_backup_chk = QCheckBox("Automatically back up DB + media when closing app")
        self.auto_backup_chk.setChecked(config.auto_backup_on_close)
        form.addRow("", self.auto_backup_chk)

        live_label = QLabel(f"Live local DB: {data_paths['db_path']}")
        live_label.setStyleSheet("color: #475569; font-size: 8.5pt;")
        live_label.setWordWrap(True)
        form.addRow("", live_label)

        layout.addLayout(form)

        # Existing backups list
        layout.addWidget(QLabel("Available Backups:"))
        self.backup_list = QListWidget()
        layout.addWidget(self.backup_list)

        bk_actions = QHBoxLayout()
        now_btn = QPushButton("Backup Now")
        now_btn.setObjectName("primaryBtn")
        now_btn.clicked.connect(self._backup_now)
        verify_btn = QPushButton("Verify Selected")
        verify_btn.clicked.connect(self._verify_selected)
        restore_btn = QPushButton("Restore Selected...")
        restore_btn.clicked.connect(self._restore_selected)
        bk_actions.addWidget(now_btn)
        bk_actions.addWidget(verify_btn)
        bk_actions.addWidget(restore_btn)
        bk_actions.addStretch()
        layout.addLayout(bk_actions)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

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
            badge = "OK" if info["valid"] else "INVALID"
            text = (
                f"[{badge}] {info['name']}  |  DB {format_size(info['db_size_bytes'])}  "
                f"|  {info['media_count']} media file(s)"
            )
            item = QListWidgetItem(text)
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
            QMessageBox.information(self, "Backup Complete", f"Verified backup saved:\n{dest}")
        except Exception as exc:
            QMessageBox.warning(self, "Backup Failed", str(exc))

    def _verify_selected(self) -> None:
        item = self.backup_list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.ItemDataRole.UserRole))
        ok, msg = verify_backup_dir(folder)
        if ok:
            QMessageBox.information(self, "Backup Verified", f"{folder.name}\n\n{msg}")
        else:
            QMessageBox.warning(self, "Backup Invalid", f"{folder.name}\n\n{msg}")

    def _restore_selected(self) -> None:
        item = self.backup_list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.ItemDataRole.UserRole))
        reply = QMessageBox.warning(
            self,
            "Restore Backup",
            f"Replace the live local database and media folder with:\n{folder.name}?\n\n"
            "Make a backup first if you have unsaved recent labels.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.on_restore_callback(folder)
            QMessageBox.information(
                self,
                "Restore Complete",
                f"Restored DB and media from:\n{folder.name}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Restore Failed", str(exc))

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
