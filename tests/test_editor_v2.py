"""Tests for in-window CorelDRAW editor v2: no fullscreen, clear controls, new tools & mark ops."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QSpinBox

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.image_render import render_annotated_qimage
from app.ui.editor_controls import THICKNESS_PRESETS
from app.ui.main_window import MainWindow
from app.ui.screenshot_editor import _constrain_line_shift, _constrain_rect_shift


def _png_bytes(size=(400, 280), color=(240, 240, 236)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_editor_opens_inside_window_without_fullscreen_or_resize(tmp_path: Path) -> None:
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
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Tag Shot")
    win = MainWindow(cfg, data_paths, store)
    win.resize(1300, 780)
    win.show()
    app.processEvents()

    try:
        orig_size = (win.width(), win.height())
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()

        # MUST NOT fullscreen, MUST NOT resize, MUST keep menu & status bar visible
        assert win.isFullScreen() is False
        assert (win.width(), win.height()) == orig_size
        assert win.menuBar().isVisible() is True
        assert win.statusBar().isVisible() is True
        assert not win.left_panel.isVisible()
        assert not win.workspace.isVisible()
        assert not win.right_panel.isVisible()

        # No tiny QSpinBox arrows in editor options bar
        assert win.shot_editor.findChildren(QSpinBox) == []
        assert THICKNESS_PRESETS == (1, 2, 3, 5, 8, 12)

        # Done restores home layout cleanly with exact same window size
        win.shot_editor.close_editor()
        app.processEvents()
        assert win.left_panel.isVisible()
        assert win.workspace.isVisible()
        assert win.right_panel.isVisible()
        assert (win.width(), win.height()) == orig_size
    finally:
        win.close()
        app.processEvents()


def test_editor_v2_styles_callout_measure_constraints_nudge_and_mark_ops(tmp_path: Path) -> None:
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
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Tools V2")
    src_img = data_paths["media_dir"] / Path(*shot["record"]["image_relpath"].split("/"))
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    try:
        win._open_image_editor("screenshot", shot["item_id"])
        ed = win.shot_editor
        c = ed.canvas

        # Shift constraints math
        rx, ry, rw, rh = _constrain_rect_shift(10, 10, 110, 50)
        assert rw == rh == 100
        lx, ly = _constrain_line_shift(0, 0, 100, 12)
        assert abs(ly) < 1.0  # snapped horizontal

        # Recent colours persist into config list
        ed.color_btn.set_color("#0078D4", emit_signal=True, record_recent=True)
        assert "#0078D4" in cfg.recent_colors

        # Add rect (with fill + dashed + opacity), callout, measure, hidden rect
        m_rect = ed.new_mark_dict("rect", {"x": 20, "y": 20, "w": 80, "h": 60}, color="#FF3B30", width=5)
        m_rect["style"].update({"fill_color": "#0078D4", "opacity": 80, "line_style": "dashed"})
        m_call = ed.new_mark_dict(
            "callout", {"px": 200, "py": 120, "tx": 250, "ty": 60}, color="#34C759", width=3, text_content="Foil here"
        )
        m_meas = ed.new_mark_dict("measure", {"x1": 40, "y1": 220, "x2": 180, "y2": 220}, color="#FFCC00", width=2)
        m_hidden = ed.new_mark_dict("rect", {"x": 300, "y": 180, "w": 40, "h": 40}, color="#FFFFFF", width=2)
        m_hidden["style"]["hidden"] = True
        ed._marks = [m_rect, m_call, m_meas, m_hidden]
        ed._persist()
        ed._refresh_marks_list()

        # Render exported image cleanly (no crash, exact dimensions, hidden mark skipped)
        rendered = render_annotated_qimage(src_img, ed._marks, None)
        assert not rendered.isNull()
        assert (rendered.width(), rendered.height()) == (400, 280)

        # Nudge unlocked mark via Arrow key (1 px) and Shift+Arrow (10 px)
        c._select_with_group(m_rect)
        old_x = m_rect["geometry"]["x"]
        c.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
        assert m_rect["geometry"]["x"] == old_x + 1
        c.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier))
        assert m_rect["geometry"]["x"] == old_x + 11

        # Lock prevents nudge and delete
        ed.toggle_lock_selected()
        assert m_rect["style"]["locked"] is True
        c.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
        assert m_rect["geometry"]["x"] == old_x + 11
        ed.delete_selected_mark()
        assert len(ed._marks) == 4  # locked mark NOT deleted
        ed.toggle_lock_selected()

        # Reorder forward/backward
        ed.reorder_selected(1)
        assert ed._marks[1]["id"] == m_rect["id"]
        ed.reorder_selected(-1)
        assert ed._marks[0]["id"] == m_rect["id"]

        # Align single mark to image left/top
        ed.align_selected("left")
        assert abs(m_rect["geometry"]["x"]) < 0.5
        ed.align_selected("top")
        assert abs(m_rect["geometry"]["y"]) < 0.5

        # Group two marks & verify selecting one selects both
        c._selected_ids = {m_rect["id"], m_call["id"]}
        ed.toggle_group_selected()
        gid = m_rect["style"]["group_id"]
        assert gid and m_call["style"]["group_id"] == gid
        c._select_with_group(m_rect)
        assert m_rect["id"] in c._selected_ids and m_call["id"] in c._selected_ids

        # Ungroup
        ed.toggle_group_selected()
        assert "group_id" not in m_rect["style"] and "group_id" not in m_call["style"]
    finally:
        win.close()
        app.processEvents()


def test_editor_sequential_mark_numbering(tmp_path: Path) -> None:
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
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Numbering Check")
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()

    try:
        win._open_image_editor("screenshot", shot["item_id"])
        ed = win.shot_editor
        ed._marks.clear()

        specs = [
            ("rect", {"x": 20, "y": 20, "w": 80, "h": 50}),
            ("callout", {"px": 150, "py": 40, "tx": 210, "ty": 20}),
            ("measure", {"x1": 20, "y1": 120, "x2": 180, "y2": 120}),
            ("arrow", {"x1": 30, "y1": 160, "x2": 120, "y2": 150}),
            ("pointer", {"x": 260, "y": 140}),
        ]
        for kind, geom in specs:
            m = ed.new_mark_dict(kind, geom, color="#0078D4", width=3, text_content="Note" if kind == "callout" else "")
            ed._marks.append(m)
        ed._refresh_marks_list()

        nums = [m["number_index"] for m in ed._marks]
        assert nums == [1, 2, 3, 4, 5]
        # Every mark row displays matching icon + number widget
        assert ed.marks_list.count() == 5
        # Duplicating adds #6 cleanly
        ed.canvas._select_with_group(ed._marks[0])
        ed.duplicate_selected_mark()
        assert ed._marks[-1]["number_index"] == 6
    finally:
        win.close()
        app.processEvents()
        store.close()
