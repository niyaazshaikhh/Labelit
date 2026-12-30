"""Workspaces Phase 3 tests: tray selection, 2D keyboard matrix, Quick Preview, reveal & batch undo."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_png(path: Path, w: int = 320, h: int = 220, color: str = "#2277CC") -> bytes:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def _make_win(tmp_path: Path, *, num_files: int = 5, with_screenshot: bool = False):
    lib = tmp_path / "lib"
    sub = lib / "sub"
    lib.mkdir()
    sub.mkdir()
    files: list[Path] = []
    for i in range(num_files):
        p = lib / f"art_{i:02d}.png"
        _make_png(p, 240 + i * 20, 160 + i * 10, "#3366AA" if i % 2 == 0 else "#AA6633")
        files.append(p)
    # One file in a subfolder for reveal-in-browser test
    sub_file = sub / "nested_cover.png"
    _make_png(sub_file, 180, 120, "#33AA66")

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        ws_list_visible=False,
    )
    store = DataStore(dp["db_path"], lib)
    ws_id = store.list_workspaces()[0]["id"]
    for p in files:
        store.add_workspace_file(p, workspace_id=ws_id)
    shot_row_id = ""
    if with_screenshot:
        png_bytes = _make_png(tmp_path / "tmp_shot.png", 300, 180, "#CC44AA")
        entry = store.add_workspace_screenshot(
            dp["media_dir"], png_bytes, width_px=300, height_px=180, source_kind="clipboard", workspace_id=ws_id
        )
        shot_row_id = entry["workspace_id"]
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 860)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, lib, sub_file, files, shot_row_id


def test_tray_selection_focus_ring_and_single_tab_stop(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, _sub_file, _files, _shot = _make_win(tmp_path, num_files=4)
    try:
        ws = win.workspace
        assert ws.cards_scroll.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert ws.cards_holder.focusPolicy() == Qt.FocusPolicy.StrongFocus

        order = list(ws._selection_order)
        c0 = ws._cards_by_row_id[order[0]]
        c1 = ws._cards_by_row_id[order[1]]
        c2 = ws._cards_by_row_id[order[2]]

        QTest.mouseClick(c0, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.tray_has_focus()
        assert ws.selected_row_ids() == [order[0]]
        assert c0.objectName() == "wsCardSelected"
        assert c0._kb_focused is True
        assert c1.objectName() == "wsCard"
        assert c1._kb_focused is False

        # Ctrl+click toggles card 2 on; focus ring moves to card 2
        QTest.mouseClick(c2, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert ws.selected_row_ids() == [order[0], order[2]]
        assert c2._kb_focused is True
        assert c0._kb_focused is False

        # Ctrl+A selects all cards
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert ws.selected_row_ids() == order

        # Esc clears selection
        win._on_escape()
        app.processEvents()
        assert ws.selected_row_ids() == []
        assert all(c.objectName() == "wsCard" for c in ws._cards_by_row_id.values())
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_dynamic_2d_keyboard_matrix_modifiers_and_copy_paths(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, _sub_file, files, _shot = _make_win(tmp_path, num_files=5)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        assert len(order) == 5

        # Narrow width so 5 cards wrap into multiple rows with a partial last row!
        win.resize(980, 860)
        ws.ws_content.setFixedWidth(480)
        ws.cards_layout.invalidate()
        ws.cards_layout.activate()
        app.processEvents()
        rows_narrow = ws.tray_row_order_geometry()
        assert len(rows_narrow) >= 2
        assert len(rows_narrow[-1]) < len(rows_narrow[0]), f"Expected partial last row, got {rows_narrow}"

        # Select top-right card in row 0, then press Down -> clamps onto last card of partial row!
        top_right = rows_narrow[0][-1]
        QTest.mouseClick(ws._cards_by_row_id[top_right], Qt.MouseButton.LeftButton)
        app.processEvents()
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Down)
        app.processEvents()
        expected_down = rows_narrow[1][min(len(rows_narrow[0]) - 1, len(rows_narrow[1]) - 1)]
        assert ws.focused_row_id() == expected_down
        assert ws.selected_row_ids() == [expected_down]

        # Home -> first card; Shift+Right -> contiguous range from fixed anchor
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Home)
        app.processEvents()
        assert ws.focused_row_id() == order[0]
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert ws.selected_row_ids() == order[:3]

        # Ctrl+End moves focus ring ONLY without clearing multi-selection
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert ws.focused_row_id() == order[-1]
        assert ws.selected_row_ids() == order[:3]
        assert ws._cards_by_row_id[order[-1]].objectName() == "wsCard"
        assert ws._cards_by_row_id[order[-1]]._kb_focused is True

        # Ctrl+Space toggles focused card into selection
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Space, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert ws.selected_row_ids() == order[:3] + [order[-1]]

        # Ctrl+Shift+C copies disk paths of selected cards
        QTest.keyClick(
            ws.cards_holder,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        app.processEvents()
        clip_lines = [ln for ln in QApplication.clipboard().text().splitlines() if ln.strip()]
        assert len(clip_lines) == 4
        assert clip_lines[0] == str(files[0])
    finally:
        win.workspace.ws_content.setMinimumWidth(0)
        win.workspace.ws_content.setMaximumWidth(16777215)
        win.close()
        app.processEvents()
        store.close()


def test_quick_preview_source_isolation_and_screenshot_support(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, _sub_file, files, shot_row_id = _make_win(tmp_path, num_files=2, with_screenshot=True)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        assert len(order) == 3
        assert shot_row_id in order

        # Focus first card (disk PNG 240x160) and press Space
        QTest.mouseClick(ws._cards_by_row_id[order[0]], Qt.MouseButton.LeftButton)
        app.processEvents()
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Space)
        app.processEvents()

        ov = win.inspector._large_overlay
        assert ov.isVisible()
        assert win._quick_preview_source == "workspace"
        assert "240×160 px" in ov.status_label.text()
        assert "1 / 3" in ov.status_label.text()

        # Center browser selection stays untouched when stepping in workspace preview
        win.explorer.clear_selection()
        QTest.keyClick(ov, Qt.Key.Key_Right)
        app.processEvents()
        assert ws.focused_row_id() == order[1]
        assert "2 / 3" in ov.status_label.text()
        assert len(win.explorer.selected_file_paths()) == 0

        # Step onto unlinked screenshot card (300x180)
        QTest.keyClick(ov, Qt.Key.Key_Right)
        app.processEvents()
        assert ws.focused_row_id() == shot_row_id
        assert "300×180 px" in ov.status_label.text()
        assert "3 / 3" in ov.status_label.text()

        # Space closes overlay and restores focus directly to tray
        QTest.keyClick(ov, Qt.Key.Key_Space)
        app.processEvents()
        assert not ov.isVisible()
        assert win._quick_preview_source == ""
        assert ws.tray_has_focus()

        # Conversely, opening preview from browser stays isolated from workspace selection
        ws_sel_before = ws.selected_row_ids()
        win._open_quick_preview(str(files[0]))
        app.processEvents()
        assert win._quick_preview_source == "browser"
        QTest.keyClick(ov, Qt.Key.Key_Escape)
        app.processEvents()
        assert ws.selected_row_ids() == ws_sel_before
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_enter_activation_and_kind_icon_reveal_in_browser(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, sub_file, files, shot_row_id = _make_win(tmp_path, num_files=6, with_screenshot=True)
    try:
        ws = win.workspace
        ws_id = ws.active_workspace_id()
        sub_entry = store.add_workspace_file(sub_file, workspace_id=ws_id)
        ws.refresh()
        app.processEvents()

        # Enter on single image card opens Labelit's built-in Image Editor (NOT external app!)
        order = list(ws._selection_order)
        QTest.mouseClick(ws._cards_by_row_id[order[0]], Qt.MouseButton.LeftButton)
        app.processEvents()
        with patch("app.services.filesystem.open_in_default_app", return_value=(True, "Opened")) as mock_open:
            QTest.keyClick(ws.cards_holder, Qt.Key.Key_Return)
            app.processEvents()
            assert mock_open.call_count == 0
            assert win.is_editor_active() is True
            win.return_to_files()
            app.processEvents()
            assert win.is_editor_active() is False

        # Context menu for single image shows "Open in Image Editor" + "Open in External App"
        _menu, _h = ws._build_card_context_menu(order[0], "file", ws._cards_by_row_id[order[0]].item_id)
        assert "Image Editor" in _h["open"].text()
        assert "open_external" in _h

        # Enter on a non-image file (.txt) still calls open_in_default_app (mocked)
        doc_path = files[0].parent / "brief.txt"
        doc_path.write_text("notes", encoding="utf-8")
        doc_entry = store.add_workspace_file(doc_path, workspace_id=ws_id)
        ws.refresh()
        app.processEvents()
        QTest.mouseClick(ws._cards_by_row_id[doc_entry["workspace_id"]], Qt.MouseButton.LeftButton)
        app.processEvents()
        with patch("app.services.filesystem.open_in_default_app", return_value=(True, "Opened")) as mock_open:
            QTest.keyClick(ws.cards_holder, Qt.Key.Key_Return)
            app.processEvents()
            assert mock_open.call_count == 1
            assert mock_open.call_args[0][0] == doc_path
        store.remove_workspace_item(doc_entry["workspace_id"])
        ws.refresh()
        app.processEvents()

        # Enter with >5 disk files asks confirmation first
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        with (
            patch("app.ui.dialog_base.ask_confirm", return_value=False) as mock_confirm,
            patch("app.services.filesystem.open_in_default_app", return_value=(True, "Opened")) as mock_open,
        ):
            QTest.keyClick(ws.cards_holder, Qt.Key.Key_Return)
            app.processEvents()
            assert mock_confirm.call_count == 1
            assert mock_open.call_count == 0

        # Click disk card's bottom-left kind_icon -> reveals parent folder & selects exact file in browser
        sub_card = ws._cards_by_row_id[sub_entry["workspace_id"]]
        assert "Show in Labelit Browser" in sub_card.kind_icon.toolTip()
        QTest.mouseClick(sub_card.kind_icon, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert Path(win.explorer.current_folder) == sub_file.parent
        assert win.explorer.selected_file_paths() == [sub_file]

        # Click unlinked screenshot card's kind_icon -> opens preview cleanly without error
        shot_card = ws._cards_by_row_id[shot_row_id]
        QTest.mouseClick(shot_card.kind_icon, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.inspector._large_overlay.isVisible()
        assert win._quick_preview_source == "workspace"
        win.inspector._large_overlay.close_overlay()
        app.processEvents()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_delete_reference_only_confirm_guard_and_batch_ctrl_z_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, lib, _sub_file, files, _shot = _make_win(tmp_path, num_files=6)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        assert len(order) == 6
        orig_bytes = {p: p.read_bytes() for p in files}

        # Select 6 cards -> Delete triggers confirmation (>5 guard)
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        with patch("app.ui.dialog_base.ask_confirm", return_value=False) as mock_confirm:
            QTest.keyClick(ws.cards_holder, Qt.Key.Key_Delete)
            app.processEvents()
            assert mock_confirm.call_count == 1
            assert len(ws._selection_order) == 6

        # Select 3 cards -> Delete removes ONLY references (no confirm needed for <=5)
        QTest.mouseClick(ws._cards_by_row_id[order[0]], Qt.MouseButton.LeftButton)
        QTest.mouseClick(ws._cards_by_row_id[order[2]], Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert len(ws.selected_row_ids()) == 3
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Delete)
        app.processEvents()

        assert len(ws._selection_order) == 3
        assert ws._selection_order == order[3:]
        # Disk files completely untouched!
        for p, b in orig_bytes.items():
            assert p.exists() and p.read_bytes() == b
        # Browser membership badges synced immediately
        member_paths = {Path(x) for x in win._explorer_ws_member_paths()}
        assert files[0] not in member_paths
        assert files[3] in member_paths

        # Batch Ctrl+Z restores ALL 3 removed references in exact original order
        QTest.keyClick(ws.cards_holder, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert ws._selection_order == order
        member_paths_after = {Path(x) for x in win._explorer_ws_member_paths()}
        assert files[0] in member_paths_after
        assert files[2] in member_paths_after
        # Status bar count synced
        assert ": 6" in win.count_label.text()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_focus_isolation_no_shortcut_leaks_to_inputs_or_other_panes(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, _sub_file, _files, _shot = _make_win(tmp_path, num_files=3)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        QTest.mouseClick(ws._cards_by_row_id[order[0]], Qt.MouseButton.LeftButton)
        app.processEvents()
        assert ws.tray_has_focus()

        # Focus Note editor -> typing Space/Delete/Ctrl+A must NOT remove cards or open preview
        note = win.workspace_inspector.note_edit
        note.setFocus()
        app.processEvents()
        assert not ws.tray_has_focus()
        QTest.keyClicks(note, "abc def")
        QTest.keyClick(note, Qt.Key.Key_Delete)
        QTest.keyClick(note, Qt.Key.Key_Space)
        app.processEvents()
        assert not win.inspector._large_overlay.isVisible()
        assert len(ws._selection_order) == 3
        assert "abc def" in note.toPlainText()

        # Focus Search edit -> Space/Delete must NOT affect tray
        win.explorer.search_edit.setFocus()
        app.processEvents()
        assert not ws.tray_has_focus()
        QTest.keyClicks(win.explorer.search_edit, "cover 1")
        app.processEvents()
        assert not win.inspector._large_overlay.isVisible()
        assert len(ws._selection_order) == 3
    finally:
        win.close()
        app.processEvents()
        store.close()
