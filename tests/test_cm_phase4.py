"""CM Phase 4 tests: ElementTypesDialog & SettingsBackupDialog polish, live backup refresh & SMB safety."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPalette
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.dialogs import ElementTypesDialog, SettingsBackupDialog
from app.ui.theme import theme_colors


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _wait_until(cond, timeout: float = 2.0) -> bool:
    app = _app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(cond())


def test_element_types_buttons_empty_state_and_keyboard(tmp_path: Path) -> None:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    try:
        # Remove seeded defaults so we can verify the empty placeholder row cleanly
        for row in list(store.list_element_types(active_only=False)):
            store.delete_element_type(row["id"])

        dlg = ElementTypesDialog(store)
        try:
            # Empty placeholder row & button enablement
            assert dlg.list_widget.count() == 1
            empty = dlg.list_widget.item(0)
            assert empty.text() == "No element types yet — add one below"
            assert not (empty.flags() & Qt.ItemFlag.ItemIsSelectable)
            assert dlg.add_btn.isEnabled() is False
            assert dlg.rename_btn.isEnabled() is False
            assert dlg.delete_btn.isEnabled() is False

            # Add button tracks non-empty input
            dlg.new_edit.setText("   ")
            assert dlg.add_btn.isEnabled() is False
            dlg.new_edit.setText("Weave Badge")
            assert dlg.add_btn.isEnabled() is True
            dlg.add_btn.click()
            assert dlg.list_widget.count() == 1
            assert dlg.list_widget.item(0).text() == "Weave Badge"

            # Selecting real row enables Rename & Delete
            dlg.list_widget.setCurrentRow(0)
            assert dlg.rename_btn.isEnabled() is True
            assert dlg.delete_btn.isEnabled() is True

            # F2 & Double-Click trigger rename; Delete triggers delete; ignored inside new_edit
            f2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
            del_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
            with patch.object(dlg, "_rename_type") as mock_ren:
                assert dlg.eventFilter(dlg.list_widget, f2) is True
                assert mock_ren.call_count == 1
                dlg.list_widget.itemDoubleClicked.emit(dlg.list_widget.item(0))
                assert mock_ren.call_count == 2
                assert dlg.eventFilter(dlg.new_edit, f2) is False
                assert mock_ren.call_count == 2

            with patch.object(dlg, "_delete_type") as mock_del:
                assert dlg.eventFilter(dlg.list_widget, del_ev) is True
                assert mock_del.call_count == 1
                assert dlg.eventFilter(dlg.new_edit, del_ev) is False
                assert mock_del.call_count == 1

            # Delete with confirm returns to empty placeholder row
            with patch("app.ui.dialogs.ask_confirm", return_value=True):
                dlg._delete_type()
            assert dlg.list_widget.count() == 1
            assert dlg.list_widget.item(0).text() == "No element types yet — add one below"
            assert dlg.rename_btn.isEnabled() is False
            assert dlg.delete_btn.isEnabled() is False
        finally:
            dlg.close()
    finally:
        store.close()


def test_settings_backup_live_refresh_smb_safety_validation_and_theme(tmp_path: Path) -> None:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    bk_dir_a = tmp_path / "backups_a"
    bk_dir_b = tmp_path / "backups_b"
    bk_dir_a.mkdir()
    bk_dir_b.mkdir()
    cfg = AppConfig(library_root=str(tmp_path), backup_dir=str(bk_dir_a))

    fake_bk = {
        "name": "bk_2026_12_30",
        "path": bk_dir_b / "bk_2026_12_30",
        "valid": True,
        "db_size_bytes": 4096,
        "media_count": 2,
    }

    def fake_list(root: Path):
        if root == bk_dir_b:
            return [fake_bk]
        return []

    with patch("app.ui.dialogs.list_backups", side_effect=fake_list) as mock_list:
        dlg = SettingsBackupDialog(cfg, data_paths, lambda _p: None)
        try:
            # Initially empty folder shows non-selectable placeholder & disables verify/restore
            assert dlg.backup_list.count() == 1
            ph = dlg.backup_list.item(0)
            assert ph.text() == "No backups found in this folder"
            assert not (ph.flags() & Qt.ItemFlag.ItemIsSelectable)
            assert dlg.verify_btn.isEnabled() is False
            assert dlg.restore_btn.isEnabled() is False

            # Changing backup_dir_edit auto-refreshes via debounce timer (no stale list!)
            dlg.backup_dir_edit.setText(str(bk_dir_b))
            assert _wait_until(
                lambda: dlg.backup_list.count() == 1 and "bk_2026_12_30" in dlg.backup_list.item(0).text()
            )
            it = dlg.backup_list.item(0)
            assert str(fake_bk["path"]) in it.toolTip()
            dlg.backup_list.setCurrentRow(0)
            assert dlg.verify_btn.isEnabled() is True
            assert dlg.restore_btn.isEnabled() is True

            # SMB backup folder skips sync list_backups() unless Refresh is clicked
            calls_before = mock_list.call_count
            with patch.object(dlg, "_net_roots", {"w:\\"}):
                dlg.backup_dir_edit.setText(r"W:\offline\backups")
                dlg._reload_backups()
                assert mock_list.call_count == calls_before
                assert dlg.backup_list.item(0).text() == "Network backup folder — click Refresh to scan"
                assert dlg.verify_btn.isEnabled() is False
                assert dlg.restore_btn.isEnabled() is False

            # Inline validation blocks empty lib_root_edit & backup_dir_edit
            dlg.lib_root_edit.setText("   ")
            dlg.backup_dir_edit.setText("")
            with patch.object(dlg, "accept") as mock_accept:
                dlg._save_and_accept()
                assert mock_accept.call_count == 0
                assert dlg.lib_root_error_lbl.isHidden() is False
                assert dlg.backup_dir_error_lbl.isHidden() is False
                assert "border:" in dlg.lib_root_edit.styleSheet().lower()
                assert "border:" in dlg.backup_dir_edit.styleSheet().lower()

            # Dark/Light theme tokens drive backup icons cleanly
            pal_light = dlg.palette()
            pal_light.setColor(QPalette.ColorRole.Window, QColor("#F4F6F9"))
            dlg.setPalette(pal_light)
            assert dlg._palette_colors()["saved_fg"] == theme_colors("light")["saved_fg"]
            assert dlg._palette_colors()["dlg_danger"] == theme_colors("light")["dlg_danger"]
            assert theme_colors("light")["saved_fg"] != theme_colors("dark")["saved_fg"]

            # Valid save accepts
            dlg.lib_root_edit.setText(str(tmp_path))
            dlg.backup_dir_edit.setText(str(bk_dir_b))
            with patch.object(dlg, "accept") as mock_accept:
                dlg._save_and_accept()
                assert mock_accept.call_count == 1
                assert cfg.backup_dir == str(bk_dir_b)
        finally:
            dlg.close()
