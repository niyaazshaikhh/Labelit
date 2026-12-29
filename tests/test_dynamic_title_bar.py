"""Tests for CorelDRAW-style dynamic window title bar ('Labelit - <context>', no version, no paths)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication

from app import __version__
from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.dialogs import SettingsBackupDialog
from app.ui.main_window import MainWindow


def test_dynamic_window_title_across_all_views_and_renames(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    img_path = lib / "summer_cover.png"
    img = QImage(64, 48, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    assert img.save(str(img_path), "PNG")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    ws1 = store.create_workspace("Summer Covers", activate=True)
    ws2 = store.create_workspace("Winter Posters", activate=False)
    shot_entry = store.add_workspace_screenshot(
        paths["media_dir"], img_path.read_bytes(), title="Front Mockup", workspace_id=ws1["id"]
    )
    shot_id = shot_entry["item_id"]

    win = MainWindow(cfg, paths, store)
    try:
        win.show()
        app.processEvents()

        # 1. Main screen: no version number, shows active workspace name
        assert win.windowTitle() == "Labelit - Summer Covers"
        assert __version__ not in win.windowTitle()

        # 2. Switch workspace -> immediate update
        win.workspace.switch_workspace(ws2["id"])
        app.processEvents()
        assert win.windowTitle() == "Labelit - Winter Posters"

        # 3. Rename workspace in right panel -> immediate update (and slash kept!)
        win.workspace_inspector.title_edit.setText("Q1 / Winter Set")
        app.processEvents()
        assert win.windowTitle() == "Labelit - Q1 / Winter Set"

        # Switch back to ws1 for screenshot editor check
        win.workspace.switch_workspace(ws1["id"])
        app.processEvents()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # 4. Search, Jobs, Links -> Labelit - <view name>
        win._switch_center_view(1)
        app.processEvents()
        assert win.windowTitle() == "Labelit - Jobs"
        win._switch_center_view(2)
        app.processEvents()
        assert win.windowTitle() == "Labelit - Search"
        win._switch_center_view(3)
        app.processEvents()
        assert win.windowTitle() == "Labelit - Links"
        win.return_to_files()
        app.processEvents()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # 5. Screenshot editor -> shows screenshot title, updates on rename, restores on close
        win._open_image_editor("screenshot", shot_id)
        app.processEvents()
        assert win.windowTitle() == "Labelit - Front Mockup"
        win.shot_editor.item_title_edit.setText("Back Cover Check")
        app.processEvents()
        assert win.windowTitle() == "Labelit - Back Cover Check"
        win.return_to_files()
        app.processEvents()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # 6. Large preview -> shows filename only (strips full path!), restores on close
        ov = win.inspector._large_overlay
        ov.show_preview(QPixmap.fromImage(img), title=str(img_path))
        app.processEvents()
        assert win.windowTitle() == "Labelit - summer_cover.png"
        assert ov.windowTitle() == "Labelit - summer_cover.png"
        assert str(tmp_path) not in win.windowTitle()
        ov.close_overlay()
        app.processEvents()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # 7. Dialogs keep their own titles
        dlg = SettingsBackupDialog(cfg, paths, lambda _p: None, parent=win)
        assert dlg.windowTitle() == "Settings & Backups"
    finally:
        win.close()
