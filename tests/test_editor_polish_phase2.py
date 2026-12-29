"""Tests for Image / Screenshot Editor Polish — Phase 2.

Covers:
1. No-op undo snapshot elimination (plain clicks on mark / resize handle / crop
   push 0 undo entries; real move / resize / crop pushes exactly 1 undo entry).
2. Coalesced arrow-key nudges (rapid burst = 1 undo entry reverting whole burst;
   flushes cleanly on timer / non-nudge action / undo / redo / close_editor).
3. Stale selection pruning after undo() / redo() (disables inspector fields,
   zero ghost selection).
4. Layered Esc exact priority: _polygon_pts -> active drag (no undo entry,
   restores pre-drag snapshot) -> clear selection -> close_editor().
5. Core keyboard engine (Delete/Backspace, Ctrl+A skipping locked & hidden,
   Ctrl+S flush) and strict typing-focus isolation across all 5 editor inputs.
"""

from __future__ import annotations

import copy
import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes(size=(480, 320), color=(240, 242, 246)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws_shot = store.add_workspace_screenshot(
        data_paths["media_dir"], _png_bytes(), title="Initial Shot", note="Initial note"
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    win._open_image_editor("screenshot", ws_shot["item_id"])
    app.processEvents()
    return app, win, store, ws_shot


def _view_pos(canvas, ix: float, iy: float) -> QPointF:
    return QPointF(canvas._pan.x() + ix * canvas._zoom, canvas._pan.y() + iy * canvas._zoom)


def _mouse_event(etype, pos: QPointF, button=Qt.MouseButton.LeftButton, buttons=None):
    if buttons is None:
        buttons = button if etype != QMouseEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    return QMouseEvent(etype, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)


def _key(key, mods=Qt.KeyboardModifier.NoModifier) -> QKeyEvent:
    return QKeyEvent(QKeyEvent.Type.KeyPress, key, mods)


def test_zero_movement_clicks_push_no_undo_and_real_drags_push_one(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        c._zoom = 1.0
        c._pan = QPointF(20, 20)

        m = ed.new_mark_dict("rect", {"x": 60, "y": 60, "w": 120, "h": 80}, color="#FF3B30", width=3)
        ed._marks.append(m)
        ed._persist()
        ed._undo_stack.clear()

        # 1. Plain click on mark body (no drag) -> 0 undo entries
        p_body = _view_pos(c, 100, 100)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_body))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_body))
        assert len(ed._undo_stack) == 0

        # 2. Plain click on resize handle (bottom-right corner, no drag) -> 0 undo entries
        p_handle = _view_pos(c, 180, 140)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_handle))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_handle))
        assert len(ed._undo_stack) == 0

        # 3. Actual move drag -> exactly 1 undo entry
        p_moved = _view_pos(c, 140, 130)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_body))
        c.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, p_moved, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_moved))
        assert len(ed._undo_stack) == 1
        assert m["geometry"]["x"] == 100

        # 4. Actual resize drag -> exactly 1 more undo entry (total 2)
        p_h_now = _view_pos(c, 220, 170)
        p_h_drag = _view_pos(c, 250, 200)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_h_now))
        c.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, p_h_drag, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_h_drag))
        assert len(ed._undo_stack) == 2

        # 5. Crop tool plain click without drag (with no prior crop) -> 0 new undo entries
        ed.set_tool("crop")
        p_crop0 = _view_pos(c, 30, 30)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_crop0))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_crop0))
        assert len(ed._undo_stack) == 2
        assert ed._crop is None

        # 6. Crop tool real drag -> exactly 1 more undo entry (total 3)
        p_crop1 = _view_pos(c, 240, 180)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p_crop0))
        c.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, p_crop1, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p_crop1))
        assert len(ed._undo_stack) == 3
        assert ed._crop is not None and ed._crop["w"] == 210

        # 7. Tiny click on existing crop preserves it & pushes 0 undo entries
        prior_crop = copy.deepcopy(ed._crop)
        c.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, _view_pos(c, 50, 50)))
        c.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, _view_pos(c, 52, 52)))
        assert len(ed._undo_stack) == 3
        assert ed._crop == prior_crop
    finally:
        win.close()
        app.processEvents()


def test_consecutive_nudges_coalesce_into_single_undo(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        m = ed.new_mark_dict("rect", {"x": 50, "y": 50, "w": 80, "h": 50}, color="#0078D4", width=3)
        ed._marks.append(m)
        c._select_with_group(m)
        ed._undo_stack.clear()

        for _ in range(10):
            assert ed.nudge_selected(1.0, 0.0) is True
        assert m["geometry"]["x"] == 60
        assert len(ed._undo_stack) == 1

        # Single undo reverts the ENTIRE 10-tap nudge burst
        ed.undo()
        assert ed.find_mark(m["id"])["geometry"]["x"] == 50
        assert len(ed._undo_stack) == 0

        # After flush (e.g., non-nudge action / tool switch), next nudge starts a new entry
        ed.nudge_selected(2.0, 0.0)
        ed.set_tool("rect")
        ed.set_tool("select")
        ed.nudge_selected(3.0, 0.0)
        assert len(ed._undo_stack) == 2
        ed.undo()
        assert ed.find_mark(m["id"])["geometry"]["x"] == 52
    finally:
        win.close()
        app.processEvents()


def test_undo_redo_prune_stale_selection_and_sync_inspector(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas

        # Create mark with undo snapshot captured prior to creation
        ed.push_undo()
        m = ed.new_mark_dict("rect", {"x": 40, "y": 40, "w": 90, "h": 60}, color="#FF3B30", width=3)
        m["element_type"] = "logo"
        m["note"] = "Temporary mark"
        ed._marks.append(m)
        c._select_with_group(m)
        ed._on_mark_selected(m["id"])
        assert ed.elem_type_combo.isEnabled() is True
        assert ed.mark_note_edit.isEnabled() is True

        # Undo creation -> selection MUST be pruned and inspector disabled
        ed.undo()
        assert ed._marks == []
        assert c._selected_id == ""
        assert c._selected_ids == set()
        assert ed.elem_type_combo.isEnabled() is False
        assert ed.mark_note_edit.isEnabled() is False
        assert ed.mark_text_edit.isEnabled() is False

        # Redo restores mark cleanly and only keeps valid IDs in _marks
        ed.redo()
        assert len(ed._marks) == 1
        assert c._selected_id == m["id"]
        assert c._selected_ids == {m["id"]}
        assert ed.elem_type_combo.isEnabled() is True
        assert ed.mark_note_edit.isEnabled() is True
    finally:
        win.close()
        app.processEvents()


def test_layered_escape_exact_priority(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        m = ed.new_mark_dict("rect", {"x": 40, "y": 40, "w": 90, "h": 60}, color="#34C759", width=3)
        orig_geo = copy.deepcopy(m["geometry"])
        ed._marks.append(m)
        c._select_with_group(m)

        # Layer 1: cancel active polygon points
        c._polygon_pts = [[10.0, 10.0], [80.0, 10.0]]
        # Also simulate an active drag + selection beneath it to verify priority
        c._dragging = True
        c._drag_mode = "move"
        c._move_snapshots = {m["id"]: copy.deepcopy(m)}
        m["geometry"]["x"] = 140
        undo_before = len(ed._undo_stack)

        win._on_escape()
        assert c._polygon_pts == []
        assert c._dragging is True
        assert win.is_editor_active() is True

        # Layer 2: cancel active drag, restoring pre-drag geometry with 0 undo entries
        win._on_escape()
        assert c._dragging is False
        assert m["geometry"] == orig_geo
        assert len(ed._undo_stack) == undo_before
        assert c._selected_id == m["id"]
        assert win.is_editor_active() is True

        # Layer 3: clear selection
        win._on_escape()
        assert c._selected_id == ""
        assert c._selected_ids == set()
        assert ed.elem_type_combo.isEnabled() is False
        assert win.is_editor_active() is True

        # Layer 4: idle & nothing selected -> close editor
        win._on_escape()
        assert win.is_editor_active() is False
    finally:
        win.close()
        app.processEvents()


def test_keyboard_engine_and_strict_typing_focus_isolation(tmp_path: Path) -> None:
    app, win, store, shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas

        m1 = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 60, "h": 40}, color="#FF3B30", width=2)
        m2 = ed.new_mark_dict("rect", {"x": 100, "y": 20, "w": 60, "h": 40}, color="#0078D4", width=2)
        m_locked = ed.new_mark_dict("rect", {"x": 180, "y": 20, "w": 60, "h": 40}, color="#FFCC00", width=2)
        m_locked["style"]["locked"] = True
        m_hidden = ed.new_mark_dict("rect", {"x": 260, "y": 20, "w": 60, "h": 40}, color="#34C759", width=2)
        m_hidden["style"]["hidden"] = True
        ed._marks.extend([m1, m2, m_locked, m_hidden])
        ed._refresh_marks_list()

        # Ctrl+A selects ONLY unlocked, visible marks
        c.keyPressEvent(_key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier))
        assert c._selected_ids == {m1["id"], m2["id"]}

        # Delete removes unlocked selected marks (leaves locked & hidden)
        c.keyPressEvent(_key(Qt.Key.Key_Delete))
        assert {m["id"] for m in ed._marks} == {m_locked["id"], m_hidden["id"]}

        # Backspace also deletes selected unlocked mark
        ed.push_undo()
        m3 = ed.new_mark_dict("rect", {"x": 20, "y": 90, "w": 60, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m3)
        c._select_with_group(m3)
        c.keyPressEvent(_key(Qt.Key.Key_Backspace))
        assert ed.find_mark(m3["id"]) is None

        # Ctrl+S flushes metadata immediately without opening export dialog
        ed.item_title_edit.setText("Flushed Title")
        ed.item_note_edit.setPlainText("Flushed note body")
        win._on_ctrl_s()
        srec = store.get_workspace_screenshot(shot["item_id"])
        assert srec["title"] == "Flushed Title"
        assert srec["note"] == "Flushed note body"
        assert win.is_editor_active() is True

        # Strict typing-focus isolation across all 5 editor text inputs
        ed.push_undo()
        m_keep = ed.new_mark_dict("text", {"x": 40, "y": 160}, color="#FFFFFF", width=2, text_content="Keep Me")
        ed._marks.append(m_keep)
        c._select_with_group(m_keep)
        ed._on_mark_selected(m_keep["id"])
        marks_count_before = len(ed._marks)
        undo_len_before = len(ed._undo_stack)

        inputs = [
            ed.item_title_edit,
            ed.item_note_edit,
            ed.mark_note_edit,
            ed.mark_text_edit,
            ed.elem_type_combo.lineEdit(),
        ]
        for w in inputs:
            assert w is not None
            w.setFocus()
            app.processEvents()
            win._undo_last_edit()
            win._redo_last_edit()
            win._on_delete_action()
            win._on_duplicate_action()
            win._on_select_all_action()
            assert len(ed._marks) == marks_count_before, f"Mark list mutated while focused on {w}"
            assert len(ed._undo_stack) == undo_len_before, f"Undo stack mutated while focused on {w}"
            assert ed.find_mark(m_keep["id"]) is not None
    finally:
        win.close()
        app.processEvents()
