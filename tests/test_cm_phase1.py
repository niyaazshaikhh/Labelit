"""CM Phase 1 tests: CommandPaletteDialog & QuickOpenDialog polish, handoff, error safety & SMB guard."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.command_palette import (
    CommandEntry,
    CommandPaletteDialog,
    _ROLE_CMD,
    _ROLE_SHORTCUT,
)
from app.ui.main_window import MainWindow
from app.ui.quick_open_dialog import QuickOpenDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_command_palette_empty_counts_nav_shortcut_data_and_error_safety() -> None:
    _app()
    host = QWidget()
    ran: list[str] = []

    def _boom() -> None:
        raise RuntimeError("boom!")

    cmds = [
        CommandEntry("Toggle Theme", "View", "Ctrl+Shift+T", lambda: ran.append("theme")),
        CommandEntry("Open Jobs", "Go", "Ctrl+J", lambda: ran.append("jobs")),
        CommandEntry("Failing Action", "Debug", "Ctrl+Alt+X", _boom),
    ]
    dlg = CommandPaletteDialog(cmds, parent=host)
    try:
        # Docstring aligned to Ctrl+Shift+P
        assert "Ctrl+Shift+P" in (__import__("app.ui.command_palette").ui.command_palette.__doc__ or "")
        assert dlg.count_label.text() == "3 commands"
        assert dlg.list_widget.currentRow() == 0

        # Shortcut stored separately for delegate right-aligned rendering (no raw [shortcut] in text)
        it0 = dlg.list_widget.item(0)
        assert it0.data(_ROLE_SHORTCUT) == "Ctrl+Shift+T"
        assert "[Ctrl+Shift+T]" not in it0.text()
        assert "Ctrl+Shift+T" in it0.toolTip()

        # Home / End / Up / Down navigation
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
        assert dlg.list_widget.currentRow() == 2
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
        assert dlg.list_widget.currentRow() == 0
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))
        assert dlg.list_widget.currentRow() == 1
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier))
        assert dlg.list_widget.currentRow() == 0

        # Empty state row is non-selectable and ignored on click / Enter
        dlg.search_edit.setText("zzzz_no_such_command")
        assert dlg.count_label.text() == "0 commands"
        assert dlg.list_widget.count() == 1
        empty_it = dlg.list_widget.item(0)
        assert empty_it.text() == "No matching commands"
        assert not (empty_it.flags() & Qt.ItemFlag.ItemIsSelectable)
        assert not (empty_it.flags() & Qt.ItemFlag.ItemIsEnabled)
        assert empty_it.data(_ROLE_CMD) is None
        dlg._run_item(empty_it)
        assert ran == []

        # Exception safety: failing command logs & calls show_error(parentWidget(), ...)
        dlg.search_edit.setText("Failing Action")
        with patch("app.ui.command_palette.show_error") as mock_err:
            dlg._run_item(dlg.list_widget.item(0))
            assert mock_err.call_count == 1
            assert mock_err.call_args[0][0] is host
            assert "boom!" in mock_err.call_args[0][2]
    finally:
        dlg.close()
        host.close()


def test_quick_open_empty_counts_nav_smb_guard_and_ctrl_shift_p_handoff(tmp_path: Path) -> None:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    try:
        f1 = tmp_path / "design_alpha.cdr"
        f2 = tmp_path / "design_beta.cdr"
        f1.write_bytes(b"a")
        f2.write_bytes(b"b")
        store.get_or_register_file(f1)
        store.get_or_register_file(f2)

        # SMB/UNC current_folder must skip sync iterdir() and show footer note while still showing DB items
        with (
            patch("app.ui.quick_open_dialog.get_network_drive_roots", return_value={"w:\\"}),
            patch.object(Path, "iterdir", side_effect=AssertionError("must not call sync iterdir on SMB")),
        ):
            dlg = QuickOpenDialog(store, current_folder=r"W:\offline\share")
            assert dlg._skipped_network_scan is True
            assert dlg.network_note_label.isHidden() is False
            assert "network folder scan skipped" in dlg.network_note_label.text().lower()
            assert dlg.list_widget.count() >= 3  # workspace + 2 DB files
            assert "matches" in dlg.count_label.text()

            # Home / End jump cleanly
            dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
            assert dlg.list_widget.currentRow() == dlg.list_widget.count() - 1
            dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
            assert dlg.list_widget.currentRow() == 0

            # Empty state row is non-selectable and ignored
            dlg.search_edit.setText("zzzz_missing_file")
            assert dlg.count_label.text() == "0 matches"
            empty = dlg.list_widget.item(0)
            assert empty.text() == "No matching files or workspaces"
            assert not (empty.flags() & Qt.ItemFlag.ItemIsSelectable)
            dlg._choose_item(empty)
            assert dlg.selected_value == ""

            # Ctrl+Shift+P sets switch_to_commands and accepts cleanly
            csp = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_P,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            )
            assert dlg.eventFilter(dlg.search_edit, csp) is True
            assert dlg.switch_to_commands is True
            dlg.close()
    finally:
        store.close()


def test_main_window_quick_open_handoff_to_command_palette(tmp_path: Path) -> None:
    app = _app()
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    try:
        def fake_exec(self_dlg):
            self_dlg.switch_to_commands = True
            return 1

        with (
            patch.object(QuickOpenDialog, "exec", fake_exec),
            patch.object(win, "_open_command_palette") as mock_cmd,
        ):
            win._open_quick_open()
            assert mock_cmd.call_count == 1
    finally:
        win.close()
        app.processEvents()
        store.close()
