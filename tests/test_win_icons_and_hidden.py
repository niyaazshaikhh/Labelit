"""Tests for native Windows shell icons and View > Show Hidden Items filtering."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import (
    FILE_ATTRIBUTE_HIDDEN,
    WindowsIconService,
    is_hidden_or_system,
)
from app.ui.main_window import MainWindow


def test_hidden_system_detection_by_name_and_windows_attribute(tmp_path: Path) -> None:
    assert is_hidden_or_system("$RECYCLE.BIN") is True
    assert is_hidden_or_system("System Volume Information") is True
    assert is_hidden_or_system("desktop.ini") is True
    assert is_hidden_or_system("Thumbs.db") is True
    assert is_hidden_or_system("normal_design.cdr") is False

    normal_file = tmp_path / "visible.cdr"
    hidden_file = tmp_path / "secret.cdr"
    normal_file.write_bytes(b"ok")
    hidden_file.write_bytes(b"hidden")

    if sys.platform == "win32":
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden_file), FILE_ATTRIBUTE_HIDDEN)
        assert is_hidden_or_system("visible.cdr", normal_file.stat()) is False
        assert is_hidden_or_system("secret.cdr", hidden_file.stat()) is True


def test_native_windows_icons_return_non_null_crisp_icons() -> None:
    app = QApplication.instance() or QApplication([])
    svc = WindowsIconService()
    for ext in (".cdr", ".pdf", ".png", ".txt"):
        ic = svc.file_type_icon(ext, size=128)
        assert not ic.isNull(), f"Null Windows icon for {ext}"
        pix = ic.pixmap(64, 64)
        assert not pix.isNull()
    folder_ic = svc.generic_folder_icon(size=128)
    assert not folder_ic.isNull()
    app.processEvents()


def test_explorer_hides_hidden_items_by_default_and_toggles_via_view_menu(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    visible = lib / "cover_visible.cdr"
    hidden_sys = lib / "desktop.ini"
    visible.write_bytes(b"vis")
    hidden_sys.write_bytes(b"ini")

    hidden_attr = lib / "hidden_flag.cdr"
    hidden_attr.write_bytes(b"hid")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden_sys), FILE_ATTRIBUTE_HIDDEN)
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden_attr), FILE_ATTRIBUTE_HIDDEN)

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    assert cfg.show_hidden_items is False

    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    # Hidden/system items hidden by default in List view
    names_default = [win.explorer.table.item(r, 0).text() for r in range(win.explorer.table.rowCount())]
    assert "cover_visible.cdr" in names_default
    assert "desktop.ini" not in names_default
    if sys.platform == "win32":
        assert "hidden_flag.cdr" not in names_default

    # Toggle View > Show Hidden Items ON
    win.act_show_hidden.setChecked(True)
    app.processEvents()
    names_shown = [win.explorer.table.item(r, 0).text() for r in range(win.explorer.table.rowCount())]
    assert "cover_visible.cdr" in names_shown
    assert "desktop.ini" in names_shown
    if sys.platform == "win32":
        assert "hidden_flag.cdr" in names_shown

    # Switch to Thumbnails view -> still shows crisp native icons and respects toggle
    win.explorer.set_view_mode("grid")
    app.processEvents()
    assert win.explorer.grid.count() == 3
    for i in range(win.explorer.grid.count()):
        assert not win.explorer.grid.item(i).icon().isNull()

    # Toggle OFF and persist on close
    win.act_show_hidden.setChecked(False)
    app.processEvents()
    assert win.explorer.grid.count() == 1
    win.close()
    app.processEvents()
    assert AppConfig.load(data_paths["root"]).show_hidden_items is False
