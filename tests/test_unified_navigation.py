"""Tests for unified Back/Forward history, hover hit-testing, and swipe guards."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication, QDialog, QMenu

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    fa = lib / "FolderA"
    fb = lib / "FolderB"
    fd = lib / "FolderD"
    for d in (fa, fb, fd):
        d.mkdir(parents=True)
    file_b = fb / "source_b.cdr"
    file_c = fd / "target_c.cdr"
    file_b.write_bytes(b"synthetic-b")
    file_c.write_bytes(b"synthetic-c")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        auto_backup_on_close=False,
        last_folder=str(fa),
        first_run_guide_shown=True,
        trackpad_swipe_nav=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    return app, win, store, fa, fb, fd, file_b, file_c


def _send_side_button(app: QApplication, widget, btn: Qt.MouseButton) -> QMouseEvent:
    pos = QPointF(10, 10)
    gpos = QPointF(widget.mapToGlobal(QPoint(10, 10)))
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        pos,
        gpos,
        btn,
        btn,
        Qt.KeyboardModifier.NoModifier,
    )
    app.sendEvent(widget, ev)
    app.processEvents()
    return ev


def _send_hwheel(app: QApplication, widget, pixel_dx: int, angle_dx: int = 0) -> QWheelEvent:
    pos = QPointF(10, 10)
    gpos = QPointF(widget.mapToGlobal(QPoint(10, 10)))
    ev = QWheelEvent(
        pos,
        gpos,
        QPoint(pixel_dx, 0),
        QPoint(angle_dx, 0),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    app.sendEvent(widget, ev)
    app.processEvents()
    return ev


def test_unified_history_folders_and_at_link_jumps(tmp_path: Path) -> None:
    app, win, store, fa, fb, fd, file_b, file_c = _make_win(tmp_path)
    try:
        rec_b = store.get_or_register_file(file_b)
        rec_c = store.get_or_register_file(file_c)

        # Start at FolderA -> FolderB -> select source_b -> @jump to target_c (FolderD)
        assert Path(win.explorer.current_folder) == fa
        win.explorer.navigate_to(fb)
        win.explorer.select_file_path(file_b)
        win.inspector.show_selection([file_b])
        app.processEvents()
        assert win._active_file_id == rec_b["id"]

        win._jump_to_reference(rec_c["id"])
        app.processEvents()
        assert Path(win.explorer.current_folder) == fd
        assert win._active_file_id == rec_c["id"]
        assert len(win._nav_history) == 3

        # Back #1 -> returns to source_b inside FolderB
        win.nav_back()
        app.processEvents()
        assert Path(win.explorer.current_folder) == fb
        assert win._active_file_id == rec_b["id"]

        # Back #2 -> returns to FolderA
        win.nav_back()
        app.processEvents()
        assert Path(win.explorer.current_folder) == fa

        # Forward #1 -> replays source_b inside FolderB
        win.nav_forward()
        app.processEvents()
        assert Path(win.explorer.current_folder) == fb
        assert win._active_file_id == rec_b["id"]

        # Forward #2 -> replays target_c inside FolderD
        win.nav_forward()
        app.processEvents()
        assert Path(win.explorer.current_folder) == fd
        assert win._active_file_id == rec_c["id"]

        # Go menu actions reflect unified state
        win._update_go_menu_state()
        assert win.act_go_back.isEnabled() is True
        assert win.act_go_fwd.isEnabled() is False
    finally:
        win.close()
        app.processEvents()


def test_side_buttons_and_swipe_work_across_all_three_panels_without_clicking(tmp_path: Path) -> None:
    app, win, _store, fa, fb, fd, _file_b, _file_c = _make_win(tmp_path)
    try:
        win.explorer.navigate_to(fb)
        win.explorer.navigate_to(fd)
        app.processEvents()

        # Deliberately keep focus on search_edit in Explorer while hovering other panels
        win.explorer.search_edit.setFocus()
        win.workspace_inspector.client_edit.setText("Hi")
        win.workspace_inspector.note_edit.setPlainText("Short note")
        app.processEvents()

        allowed_targets = [
            win.left_panel,
            win.nav_pane.tree,
            win.explorer.table.viewport(),
            win.workspace.cards_scroll.viewport(),
            win.right_panel,
            win.workspace_inspector.note_edit.viewport(),
            win.workspace_inspector.client_edit,
        ]
        for w in allowed_targets:
            assert win.is_pointer_over_nav_panel(w) is True, f"Expected allowed for {w}"

        # Back via side button hovering over left panel empty space (no click first)
        _send_side_button(app, win.left_panel, Qt.MouseButton.BackButton)
        assert Path(win.explorer.current_folder) == fb

        # Forward via side button hovering over right panel note text box (no click first)
        _send_side_button(app, win.workspace_inspector.note_edit.viewport(), Qt.MouseButton.ForwardButton)
        assert Path(win.explorer.current_folder) == fd

        # Back via trackpad swipe over Workspace empty area
        win._nav_filter._last_swipe_time = 0.0
        _send_hwheel(app, win.workspace.cards_scroll.viewport(), pixel_dx=150)
        assert Path(win.explorer.current_folder) == fb

        # Momentum / inertia immediately after swipe MUST be ignored
        _send_hwheel(app, win.workspace.cards_scroll.viewport(), pixel_dx=150)
        assert Path(win.explorer.current_folder) == fb

        # Forward via legacy angleDelta wheel over right panel client_edit (non-overflowing)
        win._nav_filter._last_swipe_time = time.monotonic() - 1.0
        _send_hwheel(app, win.inspector.client_edit, pixel_dx=0, angle_dx=-150)
        assert Path(win.explorer.current_folder) == fd

        # Back via swipe over left panel tree
        win._nav_filter._last_swipe_time = time.monotonic() - 1.0
        _send_hwheel(app, win.nav_pane.tree.viewport(), pixel_dx=140)
        assert Path(win.explorer.current_folder) == fb

        # Go menu Alt+Left / Alt+Right shortcuts stay wired
        assert win.act_go_back.shortcut().toString() == "Alt+Left"
        assert win.act_go_fwd.shortcut().toString() == "Alt+Right"
        win.act_go_back.trigger()
        assert Path(win.explorer.current_folder) == fa
        win.act_go_fwd.trigger()
        assert Path(win.explorer.current_folder) == fb
    finally:
        win.close()
        app.processEvents()


def test_blocked_over_menubar_dialog_popup_large_preview_and_editor(tmp_path: Path) -> None:
    app, win, _store, fa, fb, _fd, _file_b, _file_c = _make_win(tmp_path)
    try:
        win.explorer.navigate_to(fb)
        app.processEvents()

        # 1. Menu bar
        assert win.is_pointer_over_nav_panel(win.menuBar()) is False
        _send_side_button(app, win.menuBar(), Qt.MouseButton.BackButton)
        _send_hwheel(app, win.menuBar(), pixel_dx=160)
        assert Path(win.explorer.current_folder) == fb

        # 2. Dialog
        dlg = QDialog(win)
        dlg.show()
        app.processEvents()
        assert win.is_pointer_over_nav_panel(dlg) is False
        _send_side_button(app, dlg, Qt.MouseButton.BackButton)
        _send_hwheel(app, dlg, pixel_dx=160)
        assert Path(win.explorer.current_folder) == fb
        dlg.close()
        app.processEvents()

        # 3. Popup QMenu
        menu = QMenu(win)
        menu.addAction("Test")
        menu.popup(win.mapToGlobal(QPoint(50, 50)))
        app.processEvents()
        assert win.is_pointer_over_nav_panel(menu) is False
        _send_side_button(app, menu, Qt.MouseButton.BackButton)
        assert Path(win.explorer.current_folder) == fb
        menu.close()
        app.processEvents()

        # 4. Large preview overlay
        pm = QPixmap(64, 64)
        pm.fill(Qt.GlobalColor.blue)
        win.inspector._large_overlay.show_preview(pm, "Test Preview")
        app.processEvents()
        assert win.is_pointer_over_nav_panel(win.inspector._large_overlay) is False
        assert win.is_pointer_over_nav_panel(win.left_panel) is False
        _send_side_button(app, win.inspector._large_overlay, Qt.MouseButton.BackButton)
        _send_hwheel(app, win.inspector._large_overlay, pixel_dx=160)
        assert Path(win.explorer.current_folder) == fb
        win.inspector._large_overlay.close()
        app.processEvents()

        # 5. Screenshot editor active
        win.center_stack.setCurrentIndex(4)
        app.processEvents()
        assert win.is_editor_active() is True
        assert win.is_pointer_over_nav_panel(win.shot_editor) is False
        assert win.is_pointer_over_nav_panel(win.left_panel) is False
        _send_side_button(app, win.shot_editor, Qt.MouseButton.BackButton)
        _send_hwheel(app, win.shot_editor, pixel_dx=160)
        assert Path(win.explorer.current_folder) == fb
        win.center_stack.setCurrentIndex(0)
        app.processEvents()

        # Back works again after leaving editor
        win.nav_back()
        assert Path(win.explorer.current_folder) == fa
    finally:
        win.close()
        app.processEvents()


def test_swipe_yields_when_widget_scrolls_sideways(tmp_path: Path) -> None:
    app, win, _store, _fa, fb, _fd, _file_b, _file_c = _make_win(tmp_path)
    try:
        win.explorer.navigate_to(fb)
        app.processEvents()

        # Force horizontal overflow in the live QLineEdit inside right panel
        win.workspace_inspector.client_edit.setText("VERY_LONG_BRAND_NAME_" * 15)
        app.processEvents()
        assert win._nav_filter._can_scroll_horizontally(win.workspace_inspector.client_edit) is True
        _send_hwheel(app, win.workspace_inspector.client_edit, pixel_dx=180)
        assert Path(win.explorer.current_folder) == fb

        # Force visible horizontal scrollbar on explorer table
        win.explorer.table.setColumnWidth(0, 2000)
        app.processEvents()
        sb = win.explorer.table.horizontalScrollBar()
        if sb.isVisible() and sb.maximum() > 0:
            assert win._nav_filter._can_scroll_horizontally(win.explorer.table.viewport()) is True
            _send_hwheel(app, win.explorer.table.viewport(), pixel_dx=180)
            assert Path(win.explorer.current_folder) == fb
    finally:
        win.close()
        app.processEvents()
