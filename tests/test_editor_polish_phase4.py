"""Tests for Image / Screenshot Editor Polish — Phase 4.

Covers:
1. Interactive marks_list row Lock & Hide toggle buttons (clickable, keep row
   selection intact, update canvas + list + undo cleanly, clear tooltips).
2. Drag-to-reorder z-order inside marks_list (single undo entry, preserves
   selection, updates _marks order atomically, no-op when dropped in place).
3. Bidirectional multi-select sync (marks_list ExtendedSelection <-> canvas
   _selected_ids with zero signal ping-pong).
4. Honest save lifecycle & Retry (saving -> saved; mocked write failure on
   _persist() and flush_meta() retains dirty state and shows clickable
   "Save failed — Retry" pill; retrying recovers to "saved"; clean
   close_editor() skips redundant _persist()).
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QPushButton

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes(size=(460, 300), color=(240, 242, 246)) -> bytes:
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
        data_paths["media_dir"], _png_bytes(), title="Phase 4 Shot", note="Initial"
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    win._open_image_editor("screenshot", ws_shot["item_id"])
    app.processEvents()
    return app, win, store, ws_shot


def _row_button(marks_list, row: int, action: str) -> QPushButton:
    w = marks_list.itemWidget(marks_list.item(row))
    assert w is not None
    for b in w.findChildren(QPushButton):
        if b.property("markAction") == action:
            return b
    raise AssertionError(f"Missing {action!r} button in row {row}")


def test_marks_list_row_lock_and_hide_buttons_preserve_selection_and_undo(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        m1 = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 60, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m1)
        m2 = ed.new_mark_dict("rect", {"x": 120, "y": 20, "w": 60, "h": 40}, color="#0078D4", width=2)
        ed._marks.append(m2)
        c._selected_ids = {m1["id"]}
        c._selected_id = m1["id"]
        ed._refresh_marks_list()
        ed._undo_stack.clear()

        # Click Lock button on row 1 (m2) while row 0 (m1) is selected
        lock_b = _row_button(ed.marks_list, 1, "lock")
        assert lock_b.toolTip() == "Lock mark"
        lock_b.click()
        assert m2["style"]["locked"] is True
        assert c._selected_id == m1["id"]
        assert c._selected_ids == {m1["id"]}
        assert _row_button(ed.marks_list, 1, "lock").toolTip() == "Unlock mark"
        assert len(ed._undo_stack) == 1

        # Click Hide button on row 1 (m2)
        hide_b = _row_button(ed.marks_list, 1, "hide")
        assert hide_b.toolTip() == "Hide mark"
        hide_b.click()
        assert m2["style"]["hidden"] is True
        assert c._selected_id == m1["id"]
        assert _row_button(ed.marks_list, 1, "hide").toolTip() == "Show mark"
        assert len(ed._undo_stack) == 2

        # Undo restores hidden=False (key absent or False)
        ed.undo()
        assert bool(ed.find_mark(m2["id"])["style"].get("hidden")) is False
        assert ed.find_mark(m2["id"])["style"]["locked"] is True
    finally:
        win.close()
        app.processEvents()


def test_marks_list_drag_reorder_atomic_single_undo(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        m1 = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 50, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m1)
        m2 = ed.new_mark_dict("rect", {"x": 90, "y": 20, "w": 50, "h": 40}, color="#0078D4", width=2)
        ed._marks.append(m2)
        m3 = ed.new_mark_dict("rect", {"x": 160, "y": 20, "w": 50, "h": 40}, color="#34C759", width=2)
        ed._marks.append(m3)
        ed.canvas._selected_ids = {m1["id"]}
        ed.canvas._selected_id = m1["id"]
        ed._refresh_marks_list()
        ed._undo_stack.clear()

        # Drag row 0 (m1) to bottom (insert_row = 3)
        ed.marks_list.row_reordered.emit([m1["id"]], 3)
        assert [m["id"] for m in ed._marks] == [m2["id"], m3["id"], m1["id"]]
        assert ed.canvas._selected_id == m1["id"]
        assert len(ed._undo_stack) == 1

        # Dropping in place pushes 0 undo entries
        ed.marks_list.row_reordered.emit([m1["id"]], 3)
        assert len(ed._undo_stack) == 1

        # Undo restores exact original z-order
        ed.undo()
        assert [m["id"] for m in ed._marks] == [m1["id"], m2["id"], m3["id"]]
    finally:
        win.close()
        app.processEvents()


def test_bidirectional_multiselect_sync_without_signal_loop(tmp_path: Path) -> None:
    app, win, _store, _shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        assert ed.marks_list.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection

        m1 = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 50, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m1)
        m2 = ed.new_mark_dict("rect", {"x": 90, "y": 20, "w": 50, "h": 40}, color="#0078D4", width=2)
        ed._marks.append(m2)
        m3 = ed.new_mark_dict("rect", {"x": 160, "y": 20, "w": 50, "h": 40}, color="#34C759", width=2)
        ed._marks.append(m3)

        # Canvas -> marks_list
        ed.canvas._selected_ids = {m1["id"], m3["id"]}
        ed.canvas._selected_id = m3["id"]
        ed._on_mark_selected(m3["id"])
        sel_rows = [i for i in range(ed.marks_list.count()) if ed.marks_list.item(i).isSelected()]
        assert sel_rows == [0, 2]

        # marks_list -> Canvas
        ed.marks_list.item(0).setSelected(False)
        ed.marks_list.item(1).setSelected(True)
        ed.marks_list.item(2).setSelected(True)
        assert ed.canvas._selected_ids == {m2["id"], m3["id"]}
    finally:
        win.close()
        app.processEvents()


def test_honest_save_lifecycle_retry_and_skip_redundant_persist_on_close(tmp_path: Path) -> None:
    app, win, store, shot = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        states: list[str] = []
        ed.save_state_changed.connect(lambda st, _msg: states.append(st))

        # 1. Clean close skips redundant _persist()
        with patch.object(store, "replace_image_state", wraps=store.replace_image_state) as spy_save:
            ed._marks_dirty = False
            ed.close_editor()
            assert spy_save.call_count == 0

        # Reopen editor for failure/retry checks
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()
        states.clear()

        # 2. Failed _persist() retains _marks_dirty & shows clickable "Save failed — Retry"
        m = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 60, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m)
        with patch.object(store, "replace_image_state", side_effect=RuntimeError("Disk full")):
            ok = ed._persist()
        assert ok is False
        assert ed._marks_dirty is True
        assert ed._save_state == "error"
        assert ed.save_status_btn.text() == "Save failed — Retry"
        assert ed.save_status_btn.isEnabled() is True
        assert "Disk full" in ed.save_status_btn.toolTip()
        assert states[-1] == "error"

        # Clicking the Retry pill recovers cleanly to "saved"
        ed.save_status_btn.click()
        assert ed._marks_dirty is False
        assert ed._save_state == "saved"
        assert ed.save_status_btn.text() == "✓ Saved"
        assert len(store.get_image_marks("screenshot", shot["item_id"])) == 1

        # 3. Failed flush_meta() retains _item_meta_dirty & shows Retry pill
        ed.item_title_edit.setText("New Unsaved Title")
        assert ed._item_meta_dirty is True
        assert ed._save_state == "saving"
        with patch.object(store, "update_workspace_screenshot", side_effect=RuntimeError("DB locked")):
            meta_ok = ed.flush_meta()
        assert meta_ok is False
        assert ed._item_meta_dirty is True
        assert ed._save_state == "error"
        assert ed.save_status_btn.text() == "Save failed — Retry"
        assert "DB locked" in ed.save_status_btn.toolTip()

        # Retrying via Ctrl+S / Retry pill saves metadata & flips back to "✓ Saved"
        ed.save_status_btn.click()
        assert ed._item_meta_dirty is False
        assert ed._save_state == "saved"
        assert store.get_workspace_screenshot(shot["item_id"])["title"] == "New Unsaved Title"
    finally:
        win.close()
        app.processEvents()


def test_editor_import_paste_resize_transform_and_panel_open_by_default(tmp_path: Path) -> None:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage

    from app.services.image_render import render_annotated_qimage
    from app.ui.screenshot_editor import _resize_mark

    app, win, store, shot = _make_window(tmp_path)
    try:
        # Simulate saved collapsed right panel before opening editor
        win.config.editor_side_visible = False
        win.shot_editor.set_side_panel_visible(False)
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()
        ed = win.shot_editor

        # Right property panel ALWAYS opens by default!
        assert ed.side_panel.isVisible() is True
        assert win.config.editor_side_visible is True

        # Paste an image directly from OS clipboard
        ov_img = QImage(200, 100, QImage.Format.Format_ARGB32)
        ov_img.fill(QColor("#F59E0B"))
        cb = QApplication.clipboard()
        cb.setImage(ov_img)
        app.processEvents()
        assert ed.can_paste_anything() is True

        ed.paste_mark()
        app.processEvents()
        assert len(ed._marks) == 1
        mark = ed._marks[0]
        assert mark["kind"] == "image"
        assert ed.rotate_img_btn.isHidden() is False
        assert ed.flip_h_btn.isHidden() is False
        assert ed.flip_v_btn.isHidden() is False

        # Aspect-ratio resize (default preserves 2:1 natural_ratio)
        g = mark["geometry"]
        x0, y0 = float(g["x"]), float(g["y"])
        _resize_mark(mark, QPointF(x0 + 300.0, y0 + 260.0), keep_ratio=False)
        assert abs(float(g["w"]) - 300.0) < 1.0
        assert abs(float(g["h"]) - 150.0) < 1.0

        # Shift free-stretch overrides ratio
        _resize_mark(mark, QPointF(x0 + 220.0, y0 + 180.0), keep_ratio=True)
        assert abs(float(g["w"]) - 220.0) < 1.0
        assert abs(float(g["h"]) - 180.0) < 1.0

        # Rotate & flip update mark style cleanly
        ed.rotate_selected_image()
        ed.flip_selected_image(horizontal=True)
        ed.flip_selected_image(horizontal=False)
        assert mark["style"]["rotation"] == 90
        assert mark["style"]["flip_h"] is True
        assert mark["style"]["flip_v"] is True

        # Render annotated export includes overlay image without error
        rendered = render_annotated_qimage(ed._source_path, ed._marks, ed._crop)
        assert not rendered.isNull()
        cb.clear()
    finally:
        win.close()
        app.processEvents()
