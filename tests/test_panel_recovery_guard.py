"""Tests preventing stranded file-grid-only state and verifying layout recovery."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes(color=(40, 120, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), color).save(buf, format="PNG")
    return buf.getvalue()


def test_leaving_editor_via_search_jobs_or_links_restores_all_panels(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sub = lib / "FolderA"
    sub.mkdir()
    f1 = sub / "design.cdr"
    f1.write_bytes(b"synth")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(sub),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Ref")
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()
    try:
        # Exact original bug repro: Editor -> Search/Jobs/Links -> Esc
        for switch_fn in (
            win._open_search,
            lambda: win.act_jobs.trigger(),
            lambda: win.act_links.trigger(),
        ):
            win._open_image_editor("screenshot", shot["item_id"])
            app.processEvents()
            assert win.is_editor_active()
            assert not win.left_panel.isVisible()
            assert not win.workspace.isVisible()
            assert not win.right_panel.isVisible()
            assert not win.left_restore_strip.isVisible()

            switch_fn()
            app.processEvents()
            assert win.left_panel.isVisible()
            assert not win.workspace.isHidden()
            assert win.right_panel.isVisible()

            win._on_escape()
            app.processEvents()
            assert win.center_stack.currentIndex() == 0
            assert win.left_panel.isVisible()
            assert win.workspace.isVisible()
            assert win.right_panel.isVisible()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_hidden_panels_leave_restore_strips_and_home_restores_layout_only(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sub = lib / "DeepFolder"
    sub.mkdir()
    (sub / "a.cdr").write_bytes(b"a")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(sub),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws2 = store.create_workspace("Second WS", activate=True)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()
    try:
        # Dividers cannot collapse any panel
        assert not win.splitter.isCollapsible(0)
        assert not win.splitter.isCollapsible(1)
        assert not win.splitter.isCollapsible(2)
        assert not win.mid_splitter.isCollapsible(0)
        assert not win.mid_splitter.isCollapsible(1)
        assert win.left_panel.minimumWidth() >= 180
        assert win.right_panel.minimumWidth() >= 280
        assert win.explorer.minimumHeight() >= 120
        assert win.workspace.minimumHeight() >= 140

        # Hide every panel one by one -> each shows its clickable restore strip
        win._toggle_folders_panel(False)
        app.processEvents()
        assert not win.left_panel.isVisible()
        assert win.left_restore_strip.isVisible()

        win._toggle_workspace_panel(False)
        app.processEvents()
        assert not win.workspace.isVisible()
        assert win.ws_restore_strip.isVisible()

        win._toggle_labels_panel(False)
        app.processEvents()
        assert not win.right_panel.isVisible()
        assert win.right_restore_strip.isVisible()

        # Click individual restore strips to bring each panel back
        win.left_restore_btn.click()
        app.processEvents()
        assert win.left_panel.isVisible() and not win.left_restore_strip.isVisible()

        win.ws_restore_btn.click()
        app.processEvents()
        assert win.workspace.isVisible() and not win.ws_restore_strip.isVisible()

        win.right_restore_btn.click()
        app.processEvents()
        assert win.right_panel.isVisible() and not win.right_restore_strip.isVisible()

        # Hide all 3 again, then click always-visible Home icon -> restores layout ONLY
        cur_folder = win.explorer.current_folder
        cur_ws = win.workspace.active_workspace_id()
        assert cur_ws == ws2["id"]
        win._toggle_folders_panel(False)
        win._toggle_workspace_panel(False)
        win._toggle_labels_panel(False)
        app.processEvents()
        assert win.home_layout_action.isVisible()
        win.home_layout_action.trigger()
        app.processEvents()

        assert win.left_panel.isVisible()
        assert win.workspace.isVisible()
        assert win.right_panel.isVisible()
        assert win.explorer.current_folder == cur_folder
        assert win.workspace.active_workspace_id() == cur_ws
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_reopen_with_hidden_panels_shows_restore_layout_banner_and_preview_close(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        left_panel_visible=False,
        workspace_panel_visible=False,
        right_panel_visible=False,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()
    try:
        assert win.restore_layout_banner.isVisible()
        assert win.left_restore_strip.isVisible()
        assert win.ws_restore_strip.isVisible()
        assert win.right_restore_strip.isVisible()

        win.restore_layout_btn.click()
        app.processEvents()
        assert not win.restore_layout_banner.isVisible()
        assert win.left_panel.isVisible()
        assert win.workspace.isVisible()
        assert win.right_panel.isVisible()

        # Large preview has clear Close button + Esc closes it
        ov = win.inspector._large_overlay
        pm = QPixmap(200, 140)
        pm.fill(Qt.GlobalColor.white)
        ov.show_preview(pm, title="Test Preview")
        app.processEvents()
        assert ov.isVisible()
        assert ov.close_btn.isVisible()
        ov.close_btn.click()
        app.processEvents()
        assert not ov.isVisible()

        ov.show_preview(pm, title="Test Preview 2")
        app.processEvents()
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        app.processEvents()
        assert not ov.isVisible()
    finally:
        win.close()
        app.processEvents()
        store.close()
