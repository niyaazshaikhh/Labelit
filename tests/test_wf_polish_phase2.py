"""Tests for Workflow Canvas Polish Phase 2:
- Layered Esc exact order (search -> label_popup -> mention_popup -> wire -> clear selection -> close)
- CorelDraw arrow-key node nudging (snap ON 24px / OFF 4px / Shift 4x / coalesced undo / live edge / group move)
- Canvas-scoped zoom shortcuts (Ctrl++, Ctrl+=, Ctrl+-, Ctrl+0 -> 100%)
- Honest save lifecycle (dirty -> saving -> saved, DB error keeps queue & sets error, retry recovers, Ctrl+S flushes)
- Safe bulk-delete guard (> 5 asks confirm; Cancel preserves; Accept deletes + Undo restores)
- Enter quick action on single node (file preview / step title focus) + text-input isolation
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workflow_canvas import _FileNodeItem


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    f1 = lib / "cover_front.cdr"
    f1.write_bytes(b"synthetic-front-cover")

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "WF Phase 2")
    store.add_workspace_file(f1, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    win.workspace_inspector.workflow_btn.click()
    QApplication.processEvents()
    wc = win._workflow_canvas
    assert wc is not None
    return win, wc, store, f1


def test_layered_escape_exact_order(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, _f1 = _make_window(tmp_path)
    try:
        st = wc.add_step_node("design", scene_pos=QPointF(200, 180))
        assert st is not None
        st.setSelected(True)

        # Stack ALL transient states at once
        wc.open_search()
        wc.label_popup.setVisible(True)
        wc.np_note_edit._popup.show()
        wc.view._wire_active = True
        wc.view._wire_fixed_node = st
        app.processEvents()

        # 1. Search bar closes first & returns focus to view
        assert wc.handle_escape() == "search"
        assert not wc.search_bar.isVisible()
        assert win.is_workflow_active()

        # 2. Label popup closes second
        assert wc.handle_escape() == "label_popup"
        assert not wc.label_popup.isVisible()
        assert win.is_workflow_active()

        # 3. Mention popup closes third (without closing canvas or clearing selection)
        assert wc.handle_escape() == "mention_popup"
        assert not wc.np_note_edit._popup.isVisible()
        assert st.isSelected()
        assert win.is_workflow_active()

        # 4. Active wire drag cancels fourth
        assert wc.handle_escape() == "wire"
        assert not wc.view._wire_active
        assert st.isSelected()
        assert win.is_workflow_active()

        # 5. Selection clears fifth (still on canvas!)
        assert wc.handle_escape() == "selection"
        assert not wc.scene.selectedItems()
        assert win.is_workflow_active()

        # 6. Only when nothing is open AND nothing is selected does Esc exit canvas
        assert wc.handle_escape() == "close"
        app.processEvents()
        assert not win.is_workflow_active()
    finally:
        win.close()
        app.processEvents()


def test_arrow_nudge_snap_shift_coalesced_undo_and_group_move(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, _f1 = _make_window(tmp_path)
    try:
        n1 = wc.add_step_node("design", scene_pos=QPointF(160, 160))
        n2 = wc.add_step_node("approval", scene_pos=QPointF(460, 160))
        assert n1 is not None and n2 is not None
        wc._on_connection_dropped(n1.node_id, "out", n2.node_id, "in", "")
        edge = next(iter(wc._edges_by_id.values()))
        edge_p1_start = QPointF(edge._p1)

        # Select n1 and give focus to view (verifies _WorkflowGraphicsView bubbles arrow keys)
        wc.scene.clearSelection()
        n1.setSelected(True)
        wc.view.setFocus()
        app.processEvents()
        x0, y0 = n1.pos().x(), n1.pos().y()

        # Snap OFF: 4px per arrow, 16px with Shift
        wc._on_snap_toggled(False)
        QTest.keyClick(wc.view, Qt.Key.Key_Right)
        QTest.keyClick(wc.view, Qt.Key.Key_Right)
        QTest.keyClick(wc.view, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert abs(n1.pos().x() - (x0 + 8.0)) < 0.01
        assert abs(n1.pos().y() - (y0 + 16.0)) < 0.01
        # Incident edge updated live
        assert abs(edge._p1.x() - (edge_p1_start.x() + 8.0)) < 0.01
        assert abs(edge._p1.y() - (edge_p1_start.y() + 16.0)) < 0.01

        # One single undo reverts the entire coalesced burst back to (x0, y0)
        assert wc.undo()
        assert abs(n1.pos().x() - x0) < 0.01
        assert abs(n1.pos().y() - y0) < 0.01

        # Snap ON: 24px per arrow, 96px with Shift
        wc._on_snap_toggled(True)
        QTest.keyClick(wc.view, Qt.Key.Key_Left)
        QTest.keyClick(wc.view, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert abs(n1.pos().x() - (x0 - 24.0)) < 0.01
        assert abs(n1.pos().y() - (y0 - 96.0)) < 0.01

        # Group nudge moves member nodes together without double-offsetting
        grp = wc.create_group_from_nodes([n1, n2], "Stage")
        assert grp is not None
        wc.scene.clearSelection()
        grp.setSelected(True)
        gx0, gy0 = grp.pos().x(), grp.pos().y()
        m1x, m1y = n1.pos().x(), n1.pos().y()
        m2x, m2y = n2.pos().x(), n2.pos().y()
        wc._on_snap_toggled(True)
        QTest.keyClick(wc.view, Qt.Key.Key_Right)
        app.processEvents()
        assert abs(grp.pos().x() - (gx0 + 24.0)) < 0.01
        assert abs(n1.pos().x() - (m1x + 24.0)) < 0.01
        assert abs(n2.pos().x() - (m2x + 24.0)) < 0.01
        assert abs(grp.pos().y() - gy0) < 0.01
        assert abs(n1.pos().y() - m1y) < 0.01
        assert abs(n2.pos().y() - m2y) < 0.01
    finally:
        win.close()
        app.processEvents()


def test_canvas_zoom_shortcuts(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, _f1 = _make_window(tmp_path)
    try:
        wc.reset_zoom()
        wc.view.setFocus()
        app.processEvents()
        assert abs(wc.view.zoom_level() - 1.0) < 0.01

        QTest.keyClick(wc.view, Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        z1 = wc.view.zoom_level()
        assert z1 > 1.1

        QTest.keyClick(wc.view, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        z2 = wc.view.zoom_level()
        assert z2 > z1

        QTest.keyClick(wc.view, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert wc.view.zoom_level() < z2

        QTest.keyClick(wc.view, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert abs(wc.view.zoom_level() - 1.0) < 0.01
    finally:
        win.close()
        app.processEvents()


def test_honest_save_lifecycle_retry_and_ctrl_s(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, store, _f1 = _make_window(tmp_path)
    try:
        events: list[tuple[str, str]] = []
        wc.save_state_changed.connect(lambda st, msg: events.append((st, msg)))

        st = wc.add_step_node("design", scene_pos=QPointF(200, 180))
        assert st is not None
        st.setPos(260, 220)
        app.processEvents()
        assert wc.save_state() == "saving"
        assert "Saving" in wc.wf_save_pill.text()

        # Mock DB write failure — must keep dirty queue and show Error (never fake Saved!)
        with patch.object(store, "update_workflow_node_positions", side_effect=RuntimeError("DB locked")):
            ok = wc.flush_save()
            assert ok is False
            assert wc.save_state() == "error"
            assert "Retry" in wc.wf_save_pill.text()
            assert st.node_id in wc._pending_positions
            assert any(s == "error" for s, _ in events)

        # Clicking wf_save_pill retries & recovers to Saved
        wc.wf_save_pill.click()
        app.processEvents()
        assert wc.save_state() == "saved"
        assert "Saved" in wc.wf_save_pill.text()
        assert not wc._pending_positions

        # Ctrl+S flushes immediately without triggering Inspector export dialog
        st.setPos(300, 240)
        app.processEvents()
        assert wc.save_state() == "saving"
        with patch.object(win, "_save_prompt_bundle") as mock_export:
            wc.view.setFocus()
            QTest.keyClick(wc.view, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            mock_export.assert_not_called()
        assert wc.save_state() == "saved"
        assert not wc._pending_positions
    finally:
        win.close()
        app.processEvents()


def test_bulk_delete_guard_and_enter_quick_action_and_text_isolation(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, f1 = _make_window(tmp_path)
    try:
        # Spawn 6 step nodes (> 5 triggers ask_confirm)
        nodes = [wc.add_step_node("design", scene_pos=QPointF(100 + i * 240, 140)) for i in range(6)]
        assert all(n is not None for n in nodes)

        # Select all 6 and cancel confirm -> nothing deleted
        wc.scene.clearSelection()
        for n in nodes:
            n.setSelected(True)
        with patch("app.ui.workflow_canvas.ask_confirm", return_value=False) as mock_ask:
            assert wc.delete_selected_nodes() == 0
            mock_ask.assert_called_once()
            assert "Original files on disk will NOT be deleted" in mock_ask.call_args.args[2]
        assert wc.node_count() == 6

        # Accept confirm -> deletes all 6, Undo restores all 6
        with patch("app.ui.workflow_canvas.ask_confirm", return_value=True) as mock_ask:
            assert wc.delete_selected_nodes() == 6
            mock_ask.assert_called_once()
        assert wc.node_count() == 0
        assert wc.undo()
        assert wc.node_count() == 6

        # <= 5 deletes immediately with NO confirm dialog
        restored = list(wc._nodes_by_id.values())
        wc.scene.clearSelection()
        for n in restored[:5]:
            n.setSelected(True)
        with patch("app.ui.workflow_canvas.ask_confirm") as mock_ask:
            assert wc.delete_selected_nodes() == 5
            mock_ask.assert_not_called()
        assert wc.node_count() == 1

        # Enter on single StepNodeItem opens & focuses title edit
        single = next(iter(wc._nodes_by_id.values()))
        wc.scene.clearSelection()
        single.setSelected(True)
        wc.view.setFocus()
        QTest.keyClick(wc.view, Qt.Key.Key_Return)
        app.processEvents()
        assert wc.details_panel.isVisible()
        assert wc.np_title_edit.hasFocus()

        # Strict text-input isolation: Delete / Backspace / Arrows inside np_title_edit do NOT delete or nudge!
        x_before = single.pos().x()
        QTest.keyClick(wc.np_title_edit, Qt.Key.Key_Left)
        QTest.keyClick(wc.np_title_edit, Qt.Key.Key_Backspace)
        QTest.keyClick(wc.np_title_edit, Qt.Key.Key_Delete)
        app.processEvents()
        assert wc.node_count() == 1
        assert abs(single.pos().x() - x_before) < 0.01

        # Enter on single _FileNodeItem invokes open_file_preview callback
        wc.add_files([f1], scene_pos=QPointF(120, 320))
        fnode = next(it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem))
        previewed: list[Path] = []
        wc._open_file_preview = lambda p: previewed.append(p)
        wc.scene.clearSelection()
        fnode.setSelected(True)
        wc.view.setFocus()
        QTest.keyClick(wc.view, Qt.Key.Key_Return)
        app.processEvents()
        assert previewed == [f1]
    finally:
        win.close()
        app.processEvents()
