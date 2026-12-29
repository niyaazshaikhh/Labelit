"""Tests for Image / Screenshot Editor & Preview Overlay Polish — Phase 1.

Covers:
1. Centralized ``ed_*`` theme tokens in BOTH ``_DARK`` and ``_LIGHT``.
2. ``apply_theme(eff)`` across ``ScreenshotEditorPane``, ``_EditorCanvas``,
   ``ColorSwatchButton``, ``ThicknessDropdown``, and ``LargePreviewOverlay``
   (keeping user annotation mark stroke/fill colors untouched).
3. ``_EditorCanvas.focusOutEvent()`` and ``hideEvent()`` focus-loss safety
   aborting active ``draw``, ``move``, ``resize``, ``crop``, and ``pan`` drags,
   restoring pre-drag geometry and resetting the cursor cleanly.
4. ``ColorSwatchButton`` and ``ThicknessDropdown`` tooltips, accessible names,
   and ``Qt.FocusPolicy.TabFocus``.
"""

from __future__ import annotations

import copy
import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QHideEvent, QPixmap
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.editor_controls import ColorSwatchButton, ThicknessDropdown
from app.ui.main_window import MainWindow
from app.ui.preview_overlay import LargePreviewOverlay
from app.ui.theme import _DARK, _LIGHT, theme_colors


def _png_bytes(size=(420, 260), color=(240, 242, 246)) -> bytes:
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
        data_paths["media_dir"], _png_bytes(), title="Tag Layout", note="Check corners."
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    return app, win, ws_shot


def test_ed_tokens_present_in_dark_and_light() -> None:
    dark_ed = {k for k in _DARK if k.startswith("ed_")}
    light_ed = {k for k in _LIGHT if k.startswith("ed_")}
    assert dark_ed, "Expected ed_* tokens in _DARK"
    assert dark_ed == light_ed, f"Mismatch between _DARK and _LIGHT ed_* keys: {dark_ed ^ light_ed}"
    for key in sorted(dark_ed):
        assert isinstance(_DARK[key], str) and _DARK[key].strip(), f"Empty _DARK[{key!r}]"
        assert isinstance(_LIGHT[key], str) and _LIGHT[key].strip(), f"Empty _LIGHT[{key!r}]"
    # Key surfaces must actually differ between dark and light themes
    assert _DARK["ed_canvas_bg"] != _LIGHT["ed_canvas_bg"]
    assert _DARK["ed_toolbar_bg"] != _LIGHT["ed_toolbar_bg"]
    assert _DARK["ed_side_bg"] != _LIGHT["ed_side_bg"]
    assert _DARK["ed_options_bg"] != _LIGHT["ed_options_bg"]


def test_apply_theme_switches_chrome_and_preserves_user_mark_colors(tmp_path: Path) -> None:
    app, win, ws_shot = _make_window(tmp_path)
    try:
        win._open_image_editor("screenshot", ws_shot["item_id"])
        app.processEvents()
        ed = win.shot_editor
        canvas = ed.canvas

        # Add marks with explicit user stroke & fill colors
        m1 = ed.new_mark_dict("rect", {"x": 30, "y": 40, "w": 120, "h": 70}, color="#FF3B30", width=3)
        m1["style"]["fill_color"] = "#FFCC00"
        m2 = ed.new_mark_dict("arrow", {"x1": 220, "y1": 180, "x2": 150, "y2": 110}, color="#34C759", width=4)
        ed._marks.extend([m1, m2])
        ed._refresh_marks_list()

        # Verify default _text_bg tracks ed_text_bg_default when untouched
        canvas._text_bg = theme_colors("dark")["ed_text_bg_default"]

        # Switch to light via MainWindow
        win.config.theme = "light"
        win._apply_current_theme()
        app.processEvents()

        light = theme_colors("light")
        assert ed._eff_theme == "light"
        assert canvas._eff_theme == "light"
        assert canvas._text_bg.upper() == light["ed_text_bg_default"].upper()
        assert light["ed_options_bg"].lower() in ed.top_holder.styleSheet().lower()
        assert light["ed_toolbar_bg"].lower() in ed.toolbox_holder.styleSheet().lower()
        assert light["ed_toolbar_bg"].lower() in ed.zoom_bar.styleSheet().lower()
        assert light["ed_side_bg"].lower() in ed.side_panel.styleSheet().lower()
        assert light["ed_control_bg"].lower() in ed.color_btn.styleSheet().lower()
        assert light["ed_control_bg"].lower() in ed.thickness_btn.styleSheet().lower()

        # User mark colors must NEVER be altered by theme switch
        assert ed.find_mark(m1["id"])["style"]["color"] == "#FF3B30"
        assert ed.find_mark(m1["id"])["style"]["fill_color"] == "#FFCC00"
        assert ed.find_mark(m2["id"])["style"]["color"] == "#34C759"

        # Preview overlay also switches cleanly
        ov = win.inspector._large_overlay
        assert ov._eff_theme == "light"
        assert light["ed_preview_card_bg"].lower() in ov.img_label.styleSheet().lower()

        # Custom _text_bg must NOT be overwritten when switching back to dark
        canvas._text_bg = "#123456"
        win.config.theme = "dark"
        win._apply_current_theme()
        app.processEvents()

        dark = theme_colors("dark")
        assert ed._eff_theme == "dark"
        assert canvas._eff_theme == "dark"
        assert ov._eff_theme == "dark"
        assert canvas._text_bg == "#123456"
        assert dark["ed_options_bg"].lower() in ed.top_holder.styleSheet().lower()
        assert ed.find_mark(m1["id"])["style"]["color"] == "#FF3B30"
        assert ed.find_mark(m1["id"])["style"]["fill_color"] == "#FFCC00"
    finally:
        win.close()
        app.processEvents()


def test_controls_tooltips_accessible_names_and_tab_focus() -> None:
    app = QApplication.instance() or QApplication([])
    col = ColorSwatchButton("#0078D4", allow_none=True, recent_colors=[])
    col.set_tooltip_prefix("Stroke colour")
    assert col.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert col.toolTip() == "Stroke colour: #0078D4"
    assert col.accessibleName() == "Stroke colour: #0078D4"

    col.set_color("")
    assert col.toolTip() == "Stroke colour: Transparent / None"
    assert col.accessibleName() == "Stroke colour: Transparent / None"

    th = ThicknessDropdown(5)
    assert th.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert "Stroke width: 5 px" in th.toolTip()
    assert th.accessibleName() == "Stroke width: 5 px"
    th.set_value(12)
    assert "Stroke width: 12 px" in th.toolTip()
    assert th.accessibleName() == "Stroke width: 12 px"

    # Standalone LargePreviewOverlay theme switch
    ov = LargePreviewOverlay()
    pm = QPixmap(80, 50)
    pm.fill(Qt.GlobalColor.blue)
    ov.apply_theme("light")
    assert ov._eff_theme == "light"
    ov.apply_theme("dark")
    assert ov._eff_theme == "dark"
    ov.close_overlay()
    app.processEvents()


def test_canvas_focus_out_and_hide_abort_all_drag_modes(tmp_path: Path) -> None:
    app, win, ws_shot = _make_window(tmp_path)
    try:
        win._open_image_editor("screenshot", ws_shot["item_id"])
        app.processEvents()
        ed = win.shot_editor
        canvas = ed.canvas

        m = ed.new_mark_dict("rect", {"x": 40, "y": 50, "w": 100, "h": 60}, color="#FF3B30", width=3)
        orig_geo = copy.deepcopy(m["geometry"])
        ed._marks.append(m)

        # 1. Active "draw" aborted by focusOutEvent
        ed.set_tool("rect")
        canvas._dragging = True
        canvas._drag_mode = "draw"
        canvas._temp_mark = ed.new_mark_dict("rect", {"x": 10, "y": 10, "w": 80, "h": 40}, color="#FF3B30", width=2)
        canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert canvas._dragging is False
        assert canvas._drag_mode == ""
        assert canvas._temp_mark is None
        assert canvas.cursor().shape() == Qt.CursorShape.CrossCursor

        # 2. Active "move" aborted by focusOutEvent restores pre-drag geometry
        ed.set_tool("select")
        canvas._move_snapshots = {m["id"]: copy.deepcopy(m)}
        m["geometry"]["x"] = 180
        m["geometry"]["y"] = 190
        canvas._dragging = True
        canvas._drag_mode = "move"
        canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert canvas._dragging is False
        assert m["geometry"] == orig_geo
        assert canvas.cursor().shape() == Qt.CursorShape.ArrowCursor

        # 3. Active "resize" aborted by focusOutEvent restores pre-drag geometry
        canvas._resize_snapshot = copy.deepcopy(m)
        m["geometry"]["w"] = 260
        m["geometry"]["h"] = 190
        canvas._dragging = True
        canvas._drag_mode = "resize"
        canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert canvas._dragging is False
        assert m["geometry"] == orig_geo
        assert canvas._resize_snapshot is None

        # 4. Active "crop" aborted by hideEvent restores prior crop snapshot
        prior_crop = {"x": 10, "y": 12, "w": 200, "h": 150}
        ed.set_tool("crop")
        canvas._crop_snapshot = copy.deepcopy(prior_crop)
        ed._crop = {"x": 50, "y": 50, "w": 80, "h": 80}
        canvas._dragging = True
        canvas._drag_mode = "crop"
        canvas.hideEvent(QHideEvent())
        assert canvas._dragging is False
        assert ed._crop == prior_crop
        assert canvas._crop_snapshot is None
        assert canvas.cursor().shape() == Qt.CursorShape.CrossCursor

        # 5. Active "pan" aborted by focusOutEvent resets ClosedHandCursor -> OpenHandCursor
        ed.set_tool("pan")
        canvas.setCursor(Qt.CursorShape.ClosedHandCursor)
        canvas._dragging = True
        canvas._drag_mode = "pan"
        canvas._drag_start_pan = QPointF(0, 0)
        canvas.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert canvas._dragging is False
        assert canvas._drag_mode == ""
        assert canvas.cursor().shape() == Qt.CursorShape.OpenHandCursor
    finally:
        win.close()
        app.processEvents()
