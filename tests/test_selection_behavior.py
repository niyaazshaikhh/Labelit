"""Real mouse & keyboard tests for Workspace and Files selection behavior."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir()
    files = []
    for name in ("a.cdr", "b.cdr", "c.cdr"):
        p = lib / name
        p.write_bytes(f"data-{name}".encode())
        files.append(p)
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
    )
    store = DataStore(dp["db_path"], lib)
    ws_id = store.list_workspaces()[0]["id"]
    store.save_workspace_labels(ws_id, note="Keep this workspace note unchanged.")
    for p in files:
        store.add_workspace_file(p, workspace_id=ws_id)
    win = MainWindow(cfg, dp, store)
    win.resize(1360, 820)
    win.show()
    QApplication.processEvents()
    return win, store, files


def test_workspace_card_selection_ctrl_shift_empty_outside_esc_and_exceptions(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _files = _make_win(tmp_path)
    try:
        order = list(win.workspace._selection_order)
        assert len(order) == 3
        c0 = win.workspace._cards_by_row_id[order[0]]
        c1 = win.workspace._cards_by_row_id[order[1]]
        c2 = win.workspace._cards_by_row_id[order[2]]

        ws_note_before = win.workspace_inspector.note_edit.toPlainText()
        assert "Keep this workspace note unchanged." in ws_note_before

        # 1. Single click selects only card 0
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0]]
        assert c0.objectName() == "wsCardSelected"
        assert c1.objectName() == "wsCard"

        # Clicking card 1 selects ONLY card 1 and clears card 0
        QTest.mouseClick(c1, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[1]]
        assert c0.objectName() == "wsCard"
        assert c1.objectName() == "wsCardSelected"

        # 2. Ctrl+click adds card 0, then toggles card 0 back off
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0], order[1]]
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[1]]

        # 3. Shift+click selects contiguous range (card 0 -> card 2)
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QTest.mouseClick(c2, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0], order[1], order[2]]

        # 4. Selecting cards NEVER changes the right panel workspace note
        assert win.workspace_inspector.note_edit.toPlainText() == ws_note_before

        # 5. Exception: clicking menu bar, zoom badge, and Save Prompt KEEPS selection
        QTest.mouseClick(win.menuBar(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(4, 4))
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0], order[1], order[2]]

        win.zoom_badge.setVisible(True)
        app.processEvents()
        QTest.mouseClick(win.zoom_badge, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0], order[1], order[2]]

        # 6. Clicking empty space in Workspace clears selection
        vp = win.workspace.cards_scroll.viewport()
        empty_pt = QPoint(max(10, vp.width() - 12), max(10, vp.height() - 12))
        QTest.mouseClick(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, empty_pt)
        app.processEvents()
        assert win.workspace.selected_row_ids() == []
        assert all(c.objectName() == "wsCard" for c in (c0, c1, c2))

        # 7. Clicking outside cards (left panel) clears selection
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        assert win.workspace.selected_row_ids() == [order[0]]
        QTest.mouseClick(win.left_panel, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(8, 8))
        app.processEvents()
        assert win.workspace.selected_row_ids() == []

        # 8. Esc clears selection
        QTest.mouseClick(c1, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        assert win.workspace.selected_row_ids() == [order[1]]
        win._on_escape()
        app.processEvents()
        assert win.workspace.selected_row_ids() == []
        assert win.workspace_inspector.note_edit.toPlainText() == ws_note_before
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_explorer_files_selection_empty_outside_esc_and_keep_controls(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _files = _make_win(tmp_path)
    try:
        # List view: select row 0 -> empty space below rows deselects
        win.explorer.set_view_mode("list")
        app.processEvents()
        tv = win.explorer.table.viewport()
        r0 = win.explorer.table.visualRect(win.explorer.table.model().index(0, 0)).center()
        QTest.mouseClick(tv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, r0)
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 1

        # Clicking Files sort/view toggle keeps selection
        QTest.mouseClick(win.explorer.list_view_btn, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 1

        # Clicking empty space inside table viewport clears selection
        empty_pt = QPoint(20, max(tv.height() - 10, 150))
        assert not win.explorer.table.indexAt(empty_pt).isValid()
        QTest.mouseClick(tv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, empty_pt)
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 0

        # Grid view: select item 0, then clicking outside (workspace card) clears Files selection
        win.explorer.set_view_mode("grid")
        app.processEvents()
        gv = win.explorer.grid.viewport()
        g0 = win.explorer.grid.visualItemRect(win.explorer.grid.item(0)).center()
        QTest.mouseClick(gv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, g0)
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 1

        order = list(win.workspace._selection_order)
        c0 = win.workspace._cards_by_row_id[order[0]]
        QTest.mouseClick(c0, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 0
        assert win.workspace.selected_row_ids() == [order[0]]

        # Esc clears both Files and Workspace selections
        QTest.mouseClick(gv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, g0)
        win._on_escape()
        app.processEvents()
        assert len(win.explorer.selected_file_paths()) == 0
        assert win.workspace.selected_row_ids() == []
    finally:
        win.close()
        app.processEvents()
        store.close()
