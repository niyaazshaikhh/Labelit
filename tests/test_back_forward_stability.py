"""Stress tests for Back/Forward stability, native QMenuBar ownership, and error logging."""

from __future__ import annotations

import gc
import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.error_handler import record_error
from app.ui.main_window import MainWindow


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), (40, 120, 210)).save(buf, format="PNG")
    return buf.getvalue()


def _assert_all_actions_valid(win: MainWindow) -> None:
    assert super(MainWindow, win).menuBar() is win.menuBar()
    assert shiboken6.isValid(win.act_refresh)
    assert shiboken6.isValid(win.home_layout_action)
    for name, val in vars(win).items():
        if name.startswith(("act_", "menu_")):
            assert shiboken6.isValid(val), f"Deleted C++ object detected: {name}"


def test_back_forward_mouse_and_swipe_never_delete_menu_actions(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    f1 = lib / "Folder1"
    f2 = lib / "Folder2"
    f3 = lib / "Folder3"
    for d in (f1, f2, f3):
        d.mkdir(parents=True)
        (d / "sample.cdr").write_bytes(b"synth")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(f1),
        first_run_guide_shown=True,
        animation_mode="off",
        trackpad_swipe_nav=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="S1")
    ws1 = store.get_active_workspace_id()
    ws2 = store.create_workspace("WS2", activate=False)["id"]

    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    try:
        win.explorer.navigate_to(f2)
        win.explorer.navigate_to(f3)
        app.processEvents()

        # Cycle through Editor, menus, Jobs/Links/Search, workspaces, theme, and zoom
        for i in range(3):
            win._open_image_editor("screenshot", shot["item_id"])
            app.processEvents()
            win.shot_editor.close_editor()
            app.processEvents()

            # Trigger menu updates across menus
            win._update_file_menu_state()
            win._update_edit_menu_state()
            win._update_view_menu_state()
            win._update_go_menu_state()
            win._update_annotate_menu_state()

            # Switch workspaces
            win.workspace.switch_workspace(ws2 if i % 2 == 0 else ws1)
            app.processEvents()

            # Fire real Back / Forward mouse button events through _nav_filter
            target = win.workspace.cards_scroll.viewport()
            gp = QPointF(target.mapToGlobal(QPoint(20, 20)))
            ev_back = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(20, 20),
                gp,
                Qt.MouseButton.BackButton,
                Qt.MouseButton.BackButton,
                Qt.KeyboardModifier.NoModifier,
            )
            ev_fwd = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(20, 20),
                gp,
                Qt.MouseButton.ForwardButton,
                Qt.MouseButton.ForwardButton,
                Qt.KeyboardModifier.NoModifier,
            )
            assert win._nav_filter.eventFilter(target, ev_back) is True
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            gc.collect()
            app.processEvents()
            _assert_all_actions_valid(win)

            assert win._nav_filter.eventFilter(target, ev_fwd) is True
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            gc.collect()
            app.processEvents()
            _assert_all_actions_valid(win)

            # Fire horizontal swipe wheel event
            win._nav_filter._last_swipe_time = 0.0
            ev_swipe = QWheelEvent(
                QPointF(20, 20),
                gp,
                QPoint(180, 0),
                QPoint(180, 0),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            win._nav_filter.eventFilter(target, ev_swipe)
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            gc.collect()
            app.processEvents()
            _assert_all_actions_valid(win)

            # All main panels must remain visible when back on Files
            assert win.center_stack.currentIndex() == 0
            assert win.left_panel.isVisible()
            assert win.workspace.isVisible()
            assert win.right_panel.isVisible()

        # Verify Editor -> Search -> Back returns cleanly with all panels intact
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()
        win._open_search()
        app.processEvents()
        win.return_to_files()
        app.processEvents()
        _assert_all_actions_valid(win)
        assert win.left_panel.isVisible() and win.workspace.isVisible() and win.right_panel.isVisible()

        # Verify local error logger writes cleanly
        try:
            raise ValueError("synthetic test error")
        except ValueError as exc:
            log_file = record_error(data_paths["root"], type(exc), exc, exc.__traceback__)
        assert log_file.is_file()
        assert "synthetic test error" in log_file.read_text(encoding="utf-8")
    finally:
        win.close()
        app.processEvents()
        store.close()
