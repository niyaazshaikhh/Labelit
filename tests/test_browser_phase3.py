"""Tests for Phase 3 Selection Engine, Marquee Drag, Quick Preview & Keyboard Matrix."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QRubberBand

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path, lib: Path, view_mode: str = "grid"):
    app = QApplication.instance() or QApplication([])
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode=view_mode,
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1380, 780)
    win.show()
    app.processEvents()
    return app, win, store


def _send_key(exp, target, key: int, mods=Qt.KeyboardModifier.NoModifier, text: str = "") -> bool:
    ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, text)
    return exp.eventFilter(target, ev)


def test_selection_anchor_ctrl_a_shift_a_and_status_counts(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    folder = lib / "00_Sub"
    folder.mkdir(parents=True)
    for name in ("alpha.txt", "beta.txt", "gamma.txt"):
        (lib / name).write_text(name, encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        assert exp.visible_count() == 4

        # Ctrl+A selects all visible items (including folder) and updates status count accurately
        assert _send_key(exp, exp.grid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier) is True
        app.processEvents()
        assert exp.selected_item_count() == 4
        assert "4 sel" in win.count_label.text()

        # Ctrl+Shift+A clears selection -> 0 sel
        assert _send_key(
            exp, exp.grid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        ) is True
        app.processEvents()
        assert exp.selected_item_count() == 0
        assert "0 sel" in win.count_label.text()

        # Single row + Shift range via keyboard matrix
        exp._sel_anchor = 1
        exp._select_row_set({1}, current=1)
        assert _send_key(exp, exp.grid, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier) is True
        app.processEvents()
        assert exp._selected_rows_set() == {1, 2}
        assert exp._sel_anchor == 1

        # Esc clears selection
        win._on_escape()
        app.processEvents()
        assert exp.selected_item_count() == 0
        assert "0 sel" in win.count_label.text()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_marquee_drag_modes_cleanup_and_card_drag_safety(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    for i in range(5):
        (lib / f"f{i}.txt").write_text("x", encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        grid = exp.grid
        grid.doItemsLayout()
        app.processEvents()
        vp = grid.viewport()
        r0 = grid.visualRect(grid.model().index(0, 0))
        r1 = grid.visualRect(grid.model().index(1, 0))
        assert not r0.isEmpty() and not r1.isEmpty()

        # Find guaranteed empty start point to the right of or below items
        empty_start = QPoint(vp.width() - 10, max(vp.height() - 10, r1.bottom() + 24))
        assert not grid.indexAt(empty_start).isValid()

        # 1) Plain marquee drag over cards 0 and 1
        p_down = QMouseEvent(QEvent.Type.MouseButtonPress, empty_start, empty_start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        p_move = QMouseEvent(QEvent.Type.MouseMove, r0.center(), r0.center(), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        p_up = QMouseEvent(QEvent.Type.MouseButtonRelease, r0.center(), r0.center(), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        grid.mousePressEvent(p_down)
        grid.mouseMoveEvent(p_move)
        assert grid._marquee_active is True
        assert grid._marquee_autoscroll_timer.isActive() is True
        grid.mouseReleaseEvent(p_up)
        assert grid._marquee_active is False
        assert grid._marquee_autoscroll_timer.isActive() is False
        assert 0 in exp._selected_rows_set() and 1 in exp._selected_rows_set()

        # 2) Ctrl marquee toggles hit items against pre-drag snapshot
        pre = set(exp._selected_rows_set())
        end_pt = QPoint(r0.center().x(), r0.center().y())
        p_down_c = QMouseEvent(QEvent.Type.MouseButtonPress, empty_start, empty_start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        p_move_c = QMouseEvent(QEvent.Type.MouseMove, end_pt, end_pt, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        p_up_c = QMouseEvent(QEvent.Type.MouseButtonRelease, end_pt, end_pt, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier)
        grid.mousePressEvent(p_down_c)
        grid.mouseMoveEvent(p_move_c)
        grid.mouseReleaseEvent(p_up_c)
        # Every item intersected got toggled from pre-drag state
        assert exp._selected_rows_set() != pre

        # 3) Shift marquee unions with pre-drag snapshot
        exp._select_row_set({4}, current=4)
        grid.verticalScrollBar().setValue(0)
        app.processEvents()
        p_down_s = QMouseEvent(QEvent.Type.MouseButtonPress, empty_start, empty_start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        p_move_s = QMouseEvent(QEvent.Type.MouseMove, r0.center(), r0.center(), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        p_up_s = QMouseEvent(QEvent.Type.MouseButtonRelease, r0.center(), r0.center(), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier)
        grid.mousePressEvent(p_down_s)
        grid.mouseMoveEvent(p_move_s)
        grid.mouseReleaseEvent(p_up_s)
        sel_s = exp._selected_rows_set()
        assert 4 in sel_s and 0 in sel_s

        # 4) Pressing on a card arms drag-from-card, NOT marquee
        card_pt = r0.center()
        assert grid.indexAt(card_pt).isValid()
        grid.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, card_pt, card_pt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        assert grid._marquee_pending is False
        assert grid._drag_start_pos == card_pt
        grid.stop_marquee()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_2d_keyboard_matrix_typeahead_enter_guard_and_quick_preview(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    sub = lib / "00_Folder"
    sub.mkdir(parents=True)
    # Create 7 files + 1 folder = 8 items (partial last row on most zoom/widths)
    img_path = lib / "apple_art.png"
    Image.new("RGB", (320, 220), (30, 120, 210)).save(img_path)
    for name in ("apricot.txt", "banana.txt", "cherry.txt", "date.txt", "elder.txt", "fig.txt"):
        (lib / name).write_text(name, encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)
        exp.grid.doItemsLayout()
        app.processEvents()

        # Dynamic column count adapts when zoom changes
        exp.set_thumb_scale(0.65)
        exp.grid.doItemsLayout()
        app.processEvents()
        cols_small = exp.grid_column_count()

        exp.set_thumb_scale(1.5)
        exp.grid.doItemsLayout()
        app.processEvents()
        cols_large = exp.grid_column_count()
        assert cols_small > cols_large >= 1

        # Down moves by exact dynamic column count; clamps at end on partial final row
        exp._sel_anchor = 0
        exp._select_row_set({0}, current=0)
        assert _send_key(exp, exp.grid, Qt.Key.Key_Down) is True
        assert exp._current_index_row() == min(exp.visible_count() - 1, cols_large)

        # Ctrl+Down moves focus ring ONLY without clearing selection
        sel_before = set(exp._selected_rows_set())
        assert _send_key(exp, exp.grid, Qt.Key.Key_Down, Qt.KeyboardModifier.ControlModifier) is True
        assert exp._selected_rows_set() == sel_before
        focused = exp._current_index_row()

        # Ctrl+Space toggles focused item into existing selection
        assert _send_key(exp, exp.grid, Qt.Key.Key_Space, Qt.KeyboardModifier.ControlModifier) is True
        assert focused in exp._selected_rows_set()
        assert sel_before.issubset(exp._selected_rows_set())

        # Home & End
        assert _send_key(exp, exp.grid, Qt.Key.Key_End) is True
        assert exp._current_index_row() == exp.visible_count() - 1
        assert _send_key(exp, exp.grid, Qt.Key.Key_Home) is True
        assert exp._current_index_row() == 0

        # Type-ahead jump + repeated single-letter cycling + Esc clears buffer
        assert _send_key(exp, exp.grid, Qt.Key.Key_A, text="a") is True
        first_a = exp._current_index_row()
        assert exp._name_at_row(first_a).lower().startswith("a")
        assert _send_key(exp, exp.grid, Qt.Key.Key_A, text="a") is True
        second_a = exp._current_index_row()
        assert second_a != first_a and exp._name_at_row(second_a).lower().startswith("a")
        assert exp.clear_typeahead() is True

        # Space Quick Preview opens _large_overlay, Left/Right steps, Esc/Space closes & restores focus
        idx_img = next(i for i, p in enumerate(exp.visible_paths()) if p == img_path)
        exp._select_row_set({idx_img}, current=idx_img)
        assert _send_key(exp, exp.grid, Qt.Key.Key_Space, text=" ") is True
        app.processEvents()
        ov = win.inspector._large_overlay
        assert ov.isVisible() is True
        assert "apple_art.png" in ov.title_label.text()
        assert "320×220 px" in ov.status_label.text()

        QTest.keyClick(ov, Qt.Key.Key_Right)
        app.processEvents()
        assert exp._current_index_row() == idx_img + 1

        QTest.keyClick(ov, Qt.Key.Key_Left)
        app.processEvents()
        assert exp._current_index_row() == idx_img

        win._on_escape()
        app.processEvents()
        assert ov.isVisible() is False
        assert exp.grid.hasFocus() or QApplication.focusWidget() is exp.grid

        # Enter on >5 selected files triggers ask_confirm guard (mocked; never launches real apps)
        file_rows = {i for i, p in enumerate(exp.visible_paths()) if p.is_file()}
        assert len(file_rows) > 5
        exp._select_row_set(file_rows, current=min(file_rows))
        launched: list[str] = []
        exp.file_activated.connect(launched.append)
        with patch("app.ui.dialog_base.ask_confirm", return_value=False) as mock_confirm:
            assert _send_key(exp, exp.grid, Qt.Key.Key_Return) is True
            mock_confirm.assert_called_once()
        assert launched == []

        # Enter on single folder navigates into it
        exp._select_row_set({0}, current=0)
        assert exp.visible_paths()[0] == sub
        assert _send_key(exp, exp.grid, Qt.Key.Key_Return) is True
        app.processEvents()
        assert Path(exp.current_folder) == sub

        # Focus isolation: typing/space/backspace in search_edit or note_edit never triggers grid handlers
        exp.navigate_to(lib)
        exp.search_edit.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        assert _send_key(exp, exp.search_edit, Qt.Key.Key_Space, text=" ") is False
        assert ov.isVisible() is False
        note = win.workspace_inspector.note_edit
        note.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        assert _send_key(exp, note, Qt.Key.Key_Down) is False
        assert Path(exp.current_folder) == lib
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_card_drag_never_leaves_stuck_selection_rubberband(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    for i in range(4):
        (lib / f"item{i}.txt").write_text("hello", encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib, view_mode="grid")
    try:
        exp = win.explorer
        grid = exp.grid
        grid.doItemsLayout()
        app.processEvents()
        r0 = grid.visualRect(grid.model().index(0, 0))
        pt = r0.center()
        assert grid.indexAt(pt).isValid()

        # 1) Small pre-threshold move on a card must NOT push QListView into DragSelectingState
        grid.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, pt, pt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        p_small = pt + QPoint(4, 2)
        grid.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, p_small, p_small, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        assert grid.state() == QAbstractItemView.State.NoState
        assert grid._marquee_active is False

        # 2) Crossing drag threshold runs startDrag and leaves zero stuck state / rubber band
        p_drag = pt + QPoint(15, 10)
        with patch("app.ui.explorer_pane.QDrag.exec", return_value=Qt.DropAction.CopyAction) as mock_exec:
            grid.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, p_drag, p_drag, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            mock_exec.assert_called_once()
        assert grid.state() == QAbstractItemView.State.NoState
        assert grid._drag_start_pos is None
        assert grid._marquee_active is False
        assert not any(rb.isVisible() for rb in grid.findChildren(QRubberBand))

        # 3) If marquee is active and a MouseMove arrives with LeftButton already released, stop cleanly
        empty_start = QPoint(grid.viewport().width() - 10, max(grid.viewport().height() - 10, r0.bottom() + 24))
        grid.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, empty_start, empty_start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        grid.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, pt, pt, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        assert grid._marquee_active is True
        grid.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, pt, pt, Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        assert grid._marquee_active is False
        assert grid._marquee_autoscroll_timer.isActive() is False
        assert grid.state() == QAbstractItemView.State.NoState

        # 4) Same pre-drag / post-drag safety in List view (_DraggableTable)
        exp.set_view_mode("list")
        app.processEvents()
        tbl = exp.table
        tr0 = tbl.visualRect(tbl.model().index(0, 0))
        tpt = tr0.center()
        assert tbl.indexAt(tpt).isValid()
        tbl.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, tpt, tpt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        tp_small = tpt + QPoint(4, 2)
        tbl.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, tp_small, tp_small, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        assert tbl.state() == QAbstractItemView.State.NoState
        tp_drag = tpt + QPoint(15, 10)
        with patch("app.ui.explorer_pane.QDrag.exec", return_value=Qt.DropAction.CopyAction) as mock_exec:
            tbl.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, tp_drag, tp_drag, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            mock_exec.assert_called_once()
        assert tbl.state() == QAbstractItemView.State.NoState
        assert tbl._drag_start_pos is None
    finally:
        win.close()
        app.processEvents()
        store.close()
