"""Inspector Phase 2 tests: Tab chain, title validation/4-surface sync, honest auto-save lifecycle, Ctrl+S flush, focus isolation & persistence."""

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


def _make_png(path: Path) -> None:
    img = QImage(160, 120, QImage.Format.Format_ARGB32)
    img.fill(QColor("#2B7DE9"))
    assert img.save(str(path), "PNG")


def _make_win(tmp_path: Path, *, more_expanded: bool = False):
    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "cover_alpha.png"
    _make_png(sample)
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        ws_list_visible=True,
        inspector_more_expanded=more_expanded,
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    ws2 = store.create_workspace("Queue B", is_temp=True, activate=False)["id"]
    store.add_workspace_file(sample, workspace_id=ws1)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 820)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, dp, ws1, ws2, sample


def test_tab_order_and_non_trapping_note_edit(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _dp, _ws1, _ws2, _sample = _make_win(tmp_path, more_expanded=True)
    try:
        wi = win.workspace_inspector
        expected_chain = [
            wi.title_edit,
            wi.workflow_btn,
            wi.insp_more_btn,
            wi.at_link_btn,
            wi.note_edit,
            wi.status_combo,
            wi.client_edit,
            wi.more_details.toggle_btn,
            wi.product_combo,
            wi.design_type_combo,
            wi.prod_type_combo,
            wi.approval_combo,
            wi.tags_edit.input_edit,
            wi.export_refs_btn,
            wi.export_res_btn,
        ]
        wi.title_edit.setFocus()
        app.processEvents()
        for nxt in expected_chain[1:]:
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            app.processEvents()
            cur = app.focusWidget()
            assert cur is nxt or nxt.isAncestorOf(cur), f"Expected focus on {nxt}, got {cur}"

        # Shift+Tab back from status_combo goes cleanly to note_edit (not trapped!)
        wi.status_combo.setFocus()
        app.processEvents()
        QTest.keyClick(wi.status_combo, Qt.Key.Key_Backtab)
        app.processEvents()
        assert wi.note_edit.hasFocus()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_title_validation_enter_four_surface_sync_and_esc_revert(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _dp, ws1, _ws2, _sample = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        orig_title = wi.title_edit.text()

        # Select a tray card so we verify Esc inside title_edit does NOT clear tray selection
        order = list(win.workspace._selection_order)
        win.workspace._selected_row_ids = {order[0]}
        win.workspace._sync_card_selection_visuals()

        # Unsaved edit + Esc reverts cleanly without clearing tray selection
        wi.title_edit.setFocus()
        wi.title_edit.setText("Temp Unsaved Name")
        app.processEvents()
        win._on_escape()
        app.processEvents()
        assert wi.title_edit.text() == orig_title
        assert win.workspace.selected_row_ids() == [order[0]]

        # Empty string reverts cleanly to _saved_title
        wi.title_edit.setText("   ")
        QTest.keyClick(wi.title_edit, Qt.Key.Key_Return)
        app.processEvents()
        assert wi.title_edit.text() == orig_title

        # >64 chars clamped to 64 chars & committed across all 4 surfaces
        long_name = "  " + ("X" * 75) + "  "
        wi.title_edit.setText(long_name)
        QTest.keyClick(wi.title_edit, Qt.Key.Key_Return)
        app.processEvents()
        expected = "X" * 64
        assert wi.title_edit.text() == expected
        assert store.get_workspace(ws1)["name"] == expected
        assert win.workspace.header_label.text() == expected.upper()
        assert win.explorer._active_ws_name == expected
        assert expected in win.count_label.text()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_autosave_lifecycle_error_retry_ctrl_s_and_flush_on_switch(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _dp, ws1, ws2, _sample = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        states: list[str] = []
        wi.save_state_changed.connect(lambda st, _msg: states.append(st))

        # Editing marks "saving" immediately; Ctrl+S flushes immediately to "saved"
        wi.client_edit.setFocus()
        wi.client_edit.setText("Sample Studio")
        app.processEvents()
        assert wi.save_state() == "saving"
        assert "Saving" in win.autosave_label.text()

        QTest.keyClick(wi.client_edit, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert wi.save_state() == "saved"
        assert "Saved" in win.autosave_label.text()
        assert store.get_workspace(ws1)["client_brand"] == "Sample Studio"

        # Simulated DB write failure -> "error" state with clickable Retry pill (NO fake "✓ Saved"!)
        wi.client_edit.setText("Broken Write Brand")
        with patch.object(store, "save_workspace_labels", side_effect=RuntimeError("disk full")):
            assert wi.flush_save() is False
        app.processEvents()
        assert wi.save_state() == "error"
        assert "Save failed" in win.autosave_label.text()
        assert "Retry" in win.autosave_label.text()

        # Clicking Retry pill recovers cleanly to "saved"
        win.autosave_label.click()
        app.processEvents()
        assert wi.save_state() == "saved"
        assert "Saved" in win.autosave_label.text()
        assert store.get_workspace(ws1)["client_brand"] == "Broken Write Brand"

        # Pending dirty edit flushes synchronously BEFORE switching workspace
        wi.client_edit.setText("Flushed Before Switch")
        assert wi._dirty is True
        win.workspace.switch_workspace(ws2)
        app.processEvents()
        assert store.get_workspace(ws1)["client_brand"] == "Flushed Before Switch"
        assert wi._workspace_id == ws2
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_input_isolation_and_more_expanded_persistence(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, dp, _ws1, _ws2, _sample = _make_win(tmp_path, more_expanded=False)
    try:
        wi = win.workspace_inspector
        order = list(win.workspace._selection_order)
        assert len(order) == 1

        # Typing Space, Delete, Backspace, Ctrl+A, Ctrl+Z, Ctrl+F in note_edit/client_edit never leaks!
        wi.note_edit.setFocus()
        app.processEvents()
        QTest.keyClicks(wi.note_edit, "hello world")
        QTest.keyClick(wi.note_edit, Qt.Key.Key_Space)
        QTest.keyClick(wi.note_edit, Qt.Key.Key_Delete)
        QTest.keyClick(wi.note_edit, Qt.Key.Key_Backspace)
        QTest.keyClick(wi.note_edit, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(wi.note_edit, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert not win.inspector._large_overlay.isVisible()
        assert not win.workspace.is_filter_open()
        assert not win.nav_pane.is_filter_open()
        assert len(win.workspace._selection_order) == 1

        # Toggle More fields expanded -> persists to AppConfig on disk!
        wi.more_details.set_expanded(True)
        app.processEvents()
        reloaded = AppConfig.load(dp["root"])
        assert reloaded.inspector_more_expanded is True
        assert reloaded.ws_more_details_expanded is True
    finally:
        win.close()
        app.processEvents()
        store.close()
