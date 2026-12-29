"""Tests for Image / Screenshot Editor Polish — Phase 3.

Covers:
1. Rubber-band marquee selection on empty canvas (replace, Shift additive,
   skips locked & hidden marks, plain click clears, Esc / focus-loss cancels).
2. Middle-click drag pan in any active tool (rect, crop, etc.) preserving &
   restoring the exact tool cursor on release and focus loss.
3. Double-click existing text / callout mark to edit (1 undo on change,
   0 undo on cancel/unchanged, blocked if locked).
4. Live pixel dimension readout string & active drag pill state (rect/crop/measure).
5. Full multi-select parity: Copy/Paste/Duplicate (3 marks + internal group_id
   remapping), Lock/Hide toggle-all, Reorder preserving relative z-order,
   Group mixed selection.
6. Context menu shortcut hints, multi-select counts/enablement, and
   right-click preserving existing multi-selection.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.screenshot_editor import _format_drag_dimension


def _png_bytes(size=(500, 360), color=(240, 242, 246)) -> bytes:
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
        data_paths["media_dir"], _png_bytes(), title="Phase 3 Shot", note="Testing"
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    win._open_image_editor("screenshot", ws_shot["item_id"])
    app.processEvents()
    return app, win


def _vp(canvas, ix: float, iy: float) -> QPointF:
    return QPointF(canvas._pan.x() + ix * canvas._zoom, canvas._pan.y() + iy * canvas._zoom)


def _mev(etype, pos: QPointF, button=Qt.MouseButton.LeftButton, buttons=None, mods=Qt.KeyboardModifier.NoModifier):
    if buttons is None:
        buttons = button if etype != QMouseEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    return QMouseEvent(etype, pos, pos, button, buttons, mods)


def test_marquee_selection_replace_additive_skip_locked_hidden_and_abort(tmp_path: Path) -> None:
    app, win = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        c._zoom = 1.0
        c._pan = QPointF(10, 10)

        m1 = ed.new_mark_dict("rect", {"x": 40, "y": 40, "w": 60, "h": 40}, color="#FF3B30", width=2)
        ed._marks.append(m1)
        m2 = ed.new_mark_dict("rect", {"x": 140, "y": 40, "w": 60, "h": 40}, color="#0078D4", width=2)
        ed._marks.append(m2)
        m3 = ed.new_mark_dict("rect", {"x": 340, "y": 240, "w": 60, "h": 40}, color="#34C759", width=2)
        ed._marks.append(m3)
        m_locked = ed.new_mark_dict("rect", {"x": 80, "y": 40, "w": 40, "h": 40}, color="#FFCC00", width=2)
        m_locked["style"]["locked"] = True
        ed._marks.append(m_locked)
        m_hidden = ed.new_mark_dict("rect", {"x": 110, "y": 40, "w": 40, "h": 40}, color="#FFFFFF", width=2)
        m_hidden["style"]["hidden"] = True
        ed._marks.append(m_hidden)

        ed.set_tool("select")

        # Drag marquee over m1, m2, m_locked, m_hidden (plain replace)
        p0, p1 = _vp(c, 20, 20), _vp(c, 220, 110)
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, p0))
        c.mouseMoveEvent(_mev(QMouseEvent.Type.MouseMove, p1, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        assert c._marquee_rect_view is not None
        c.mouseReleaseEvent(_mev(QMouseEvent.Type.MouseButtonRelease, p1))
        assert c._marquee_rect_view is None
        assert c._selected_ids == {m1["id"], m2["id"]}

        # Shift+marquee over m3 adds m3 without losing m1, m2
        p2, p3 = _vp(c, 320, 220), _vp(c, 420, 300)
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, p2, mods=Qt.KeyboardModifier.ShiftModifier))
        c.mouseMoveEvent(_mev(QMouseEvent.Type.MouseMove, p3, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        c.mouseReleaseEvent(_mev(QMouseEvent.Type.MouseButtonRelease, p3))
        assert c._selected_ids == {m1["id"], m2["id"], m3["id"]}

        # Esc cancels active marquee cleanly
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, _vp(c, 5, 5)))
        c.mouseMoveEvent(_mev(QMouseEvent.Type.MouseMove, _vp(c, 250, 200), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        assert c._marquee_rect_view is not None
        ed.handle_escape()
        assert c._dragging is False
        assert c._marquee_rect_view is None
        assert c._selected_ids == {m1["id"], m2["id"], m3["id"]}

        # Plain click (<5px) clears selection
        p_empty = _vp(c, 460, 20)
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, p_empty))
        c.mouseReleaseEvent(_mev(QMouseEvent.Type.MouseButtonRelease, p_empty))
        assert c._selected_ids == set()
        assert c._selected_id == ""
    finally:
        win.close()
        app.processEvents()


def test_middle_click_pan_restores_active_tool_cursor(tmp_path: Path) -> None:
    app, win = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        ed.set_tool("rect")
        assert c.cursor().shape() == Qt.CursorShape.CrossCursor

        start_pan = QPointF(c._pan)
        p0, p1 = QPointF(100, 100), QPointF(160, 145)
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, p0, button=Qt.MouseButton.MiddleButton))
        assert c.cursor().shape() == Qt.CursorShape.ClosedHandCursor
        c.mouseMoveEvent(_mev(QMouseEvent.Type.MouseMove, p1, Qt.MouseButton.NoButton, Qt.MouseButton.MiddleButton))
        assert c._pan.x() == start_pan.x() + 60
        assert c._pan.y() == start_pan.y() + 45
        c.mouseReleaseEvent(_mev(QMouseEvent.Type.MouseButtonRelease, p1, button=Qt.MouseButton.MiddleButton))
        assert c.cursor().shape() == Qt.CursorShape.CrossCursor

        # Focus loss mid-middle-pan also restores CrossCursor
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, p0, button=Qt.MouseButton.MiddleButton))
        assert c.cursor().shape() == Qt.CursorShape.ClosedHandCursor
        c.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert c._dragging is False
        assert c.cursor().shape() == Qt.CursorShape.CrossCursor
    finally:
        win.close()
        app.processEvents()


def test_double_click_edit_text_and_callout_with_undo_and_lock_guard(tmp_path: Path) -> None:
    app, win = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        c._zoom = 1.0
        c._pan = QPointF(0, 0)

        m_txt = ed.new_mark_dict("text", {"x": 80, "y": 80}, color="#FF3B30", width=2, text_content="Old Label")
        ed._marks.append(m_txt)
        m_call = ed.new_mark_dict(
            "callout", {"px": 220, "py": 120, "tx": 280, "ty": 80}, color="#0078D4", width=3, text_content="Margin"
        )
        ed._marks.append(m_call)
        ed.set_tool("select")
        ed._undo_stack.clear()

        # Edit text -> 1 undo entry
        with patch("app.ui.dialog_base.ask_text", return_value=("Updated Label", True)):
            c.mouseDoubleClickEvent(_mev(QMouseEvent.Type.MouseButtonDblClick, _vp(c, 90, 82)))
        assert m_txt["text_content"] == "Updated Label"
        assert len(ed._undo_stack) == 1
        assert ed.mark_text_edit.text() == "Updated Label"

        # Cancel dialog -> 0 new undo entries
        with patch("app.ui.dialog_base.ask_text", return_value=("Ignored", False)):
            c.mouseDoubleClickEvent(_mev(QMouseEvent.Type.MouseButtonDblClick, _vp(c, 90, 82)))
        assert m_txt["text_content"] == "Updated Label"
        assert len(ed._undo_stack) == 1

        # Unchanged text -> 0 new undo entries
        with patch("app.ui.dialog_base.ask_text", return_value=("Updated Label", True)):
            c.mouseDoubleClickEvent(_mev(QMouseEvent.Type.MouseButtonDblClick, _vp(c, 90, 82)))
        assert len(ed._undo_stack) == 1

        # Locked mark blocked
        m_call["style"]["locked"] = True
        with patch("app.ui.dialog_base.ask_text", return_value=("Should Not Change", True)) as mock_ask:
            c.mouseDoubleClickEvent(_mev(QMouseEvent.Type.MouseButtonDblClick, _vp(c, 220, 120)))
            mock_ask.assert_not_called()
        assert m_call["text_content"] == "Margin"
    finally:
        win.close()
        app.processEvents()


def test_live_dimension_readout_helper_and_drag_state(tmp_path: Path) -> None:
    assert _format_drag_dimension("crop", None, {"x": 10, "y": 10, "w": 240.4, "h": 119.6}) == "240 × 120 px"
    assert _format_drag_dimension("draw", {"kind": "rect", "geometry": {"w": 80, "h": 50}}, None) == "80 × 50 px"
    assert (
        _format_drag_dimension("draw", {"kind": "measure", "geometry": {"x1": 0, "y1": 0, "x2": 30, "y2": 40}}, None)
        == "50 px"
    )
    assert _format_drag_dimension("pan", None, None) == ""

    app, win = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        c._zoom = 1.0
        c._pan = QPointF(0, 0)
        ed.set_tool("rect")
        c.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, QPointF(20, 20)))
        c.mouseMoveEvent(_mev(QMouseEvent.Type.MouseMove, QPointF(170, 100), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        assert c._live_dim_text == "150 × 80 px"
        c.mouseReleaseEvent(_mev(QMouseEvent.Type.MouseButtonRelease, QPointF(170, 100)))
        assert c._live_dim_text == ""
    finally:
        win.close()
        app.processEvents()


def test_multi_select_parity_and_context_menu(tmp_path: Path) -> None:
    app, win = _make_window(tmp_path)
    try:
        ed = win.shot_editor
        c = ed.canvas
        c._zoom = 1.0
        c._pan = QPointF(0, 0)

        m1 = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 50, "h": 40}, color="#FF3B30", width=2)
        m1["style"]["group_id"] = "grpA"
        ed._marks.append(m1)
        m2 = ed.new_mark_dict("rect", {"x": 90, "y": 20, "w": 50, "h": 40}, color="#0078D4", width=2)
        m2["style"]["group_id"] = "grpA"
        ed._marks.append(m2)
        m3 = ed.new_mark_dict("rect", {"x": 160, "y": 20, "w": 50, "h": 40}, color="#34C759", width=2)
        ed._marks.append(m3)
        m_other = ed.new_mark_dict("rect", {"x": 240, "y": 20, "w": 50, "h": 40}, color="#FFCC00", width=2)
        ed._marks.append(m_other)

        # Select 3 marks: m1, m2 (grouped as grpA) + m3 (ungrouped)
        c._selected_ids = {m1["id"], m2["id"], m3["id"]}
        c._selected_id = m3["id"]

        # Context menu reflects multi-select counts and shortcut hints
        menu = ed.build_canvas_context_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert any("Copy (3)" in t and "Ctrl+C" in t for t in labels)
        assert any("Paste" in t and "Ctrl+V" in t for t in labels)
        assert any("Duplicate (3)" in t and "Ctrl+D" in t for t in labels)
        assert any("Delete (3)" in t and "Del" in t for t in labels)
        assert any("Select All" in t and "Ctrl+A" in t for t in labels)
        assert any("Lock (3)" in t for t in labels)
        assert any("Hide (3)" in t for t in labels)
        assert any("Group (3)" in t and "Ctrl+G" in t for t in labels)

        # Right-clicking m1 (inside multi-selection) preserves all 3 selected IDs
        with patch.object(ed, "show_canvas_context_menu"):
            c._on_context_menu(QPoint(35, 35))
        assert c._selected_ids == {m1["id"], m2["id"], m3["id"]}

        # Copy + Paste 3 marks remaps internal group_id independently of grpA
        ed.copy_selected_mark()
        ed.paste_mark()
        assert len(ed._marks) == 7
        pasted = [m for m in ed._marks if m["id"] in c._selected_ids]
        assert len(pasted) == 3
        pasted_gids = {m["style"].get("group_id") for m in pasted}
        assert "grpA" not in pasted_gids
        non_empty = [g for g in pasted_gids if g]
        assert len(non_empty) == 1  # the two cloned grouped marks share ONE new group_id

        # Duplicate selected (3 -> +3 = 10)
        ed.duplicate_selected_mark()
        assert len(ed._marks) == 10

        # Lock / Unlock ALL selected
        c._selected_ids = {m1["id"], m2["id"], m3["id"]}
        c._selected_id = m1["id"]
        m1["style"]["locked"] = True
        ed.toggle_lock_selected()  # mixed -> lock ALL
        assert all((m.get("style") or {}).get("locked") for m in (m1, m2, m3))
        ed.toggle_lock_selected()  # all locked -> unlock ALL
        assert all(not (m.get("style") or {}).get("locked") for m in (m1, m2, m3))

        # Hide / Show ALL selected
        m2["style"]["hidden"] = True
        ed.toggle_hide_selected()  # mixed -> hide ALL
        assert all((m.get("style") or {}).get("hidden") for m in (m1, m2, m3))
        ed.toggle_hide_selected()  # all hidden -> show ALL
        assert all(not (m.get("style") or {}).get("hidden") for m in (m1, m2, m3))

        # Reorder preserves relative z-order atomically
        ed._marks = [m1, m_other, m2, m3]
        c._selected_ids = {m1["id"], m2["id"]}
        c._selected_id = m1["id"]
        ed.reorder_selected(1)
        assert [m["id"] for m in ed._marks] == [m_other["id"], m1["id"], m3["id"], m2["id"]]

        # Group mixed selection -> ONE shared fresh group_id, then Ungroup
        c._selected_ids = {m1["id"], m2["id"], m3["id"]}
        ed.toggle_group_selected()
        new_gids = {m["style"].get("group_id") for m in (m1, m2, m3)}
        assert len(new_gids) == 1 and next(iter(new_gids)) not in (None, "", "grpA")
        ed.toggle_group_selected()
        assert all(not (m.get("style") or {}).get("group_id") for m in (m1, m2, m3))
    finally:
        win.close()
        app.processEvents()
