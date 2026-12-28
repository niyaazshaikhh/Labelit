"""Tests for context-aware zoom shortcuts (main & numpad), Ctrl+wheel, persistence, and accessibility."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.shortcuts import SHORTCUT_BY_ID


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (40, 120, 210)).save(buf, format="PNG")
    return buf.getvalue()


def test_context_zoom_keys_targets_persistence_and_accessibility(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "sample.cdr"
    f1.write_bytes(b"synth")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Zoom Shot")
    store.add_workspace_file(f1)

    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    try:
        # Shortcuts registered and editable
        assert "zoom_in" in SHORTCUT_BY_ID
        assert "zoom_out" in SHORTCUT_BY_ID
        assert "zoom_fit" in SHORTCUT_BY_ID
        win._update_view_menu_state()
        assert win.act_zoom_in.isEnabled()
        assert win.act_zoom_out.isEnabled()
        assert win.act_zoom_fit.isEnabled()

        # 1) Whole UI zoom when pointer is over side/other areas (main '=', '+', numpad '+', '-', '0')
        monkeypatch.setattr(QApplication, "widgetAt", staticmethod(lambda _pos: win.right_panel))
        ev_eq = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier, "=")
        assert win._zoom_filter.eventFilter(win, ev_eq) is True
        assert abs(win.config.ui_zoom - 1.1) < 0.01
        assert win.zoom_badge.isVisible() and "UI 110%" in win.zoom_badge.text()

        ev_num_plus = QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Plus,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.KeypadModifier,
            "+",
        )
        assert win._zoom_filter.eventFilter(win, ev_num_plus) is True
        assert abs(win.config.ui_zoom - 1.2) < 0.01

        ev_minus = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier, "-")
        assert win._zoom_filter.eventFilter(win, ev_minus) is True
        assert abs(win.config.ui_zoom - 1.1) < 0.01

        ev_num_0 = QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_0,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.KeypadModifier,
            "0",
        )
        assert win._zoom_filter.eventFilter(win, ev_num_0) is True
        assert abs(win.config.ui_zoom - 1.0) < 0.01

        # 2) Accessibility at smallest (75%), normal (100%), and largest (150%) UI zoom
        for scale in (0.75, 1.0, 1.5):
            win.apply_ui_zoom(scale)
            app.processEvents()
            assert win.home_layout_action.isVisible()
            assert win.workspace_inspector.save_prompt_btn.isVisible()
            assert win.act_reset_layout.isEnabled()
        win.apply_ui_zoom(1.0)

        # 3) Files hover changes thumbnail size ONLY (not UI zoom)
        monkeypatch.setattr(QApplication, "widgetAt", staticmethod(lambda _pos: win.explorer.grid))
        base_icon_w = win.explorer.grid.iconSize().width()
        win.dispatch_zoom("in", use_pointer=True)
        assert win.explorer.grid.iconSize().width() > base_icon_w
        assert abs(win.config.ui_zoom - 1.0) < 0.01
        assert "Files" in win.zoom_badge.text()

        # 4) Workspace hover changes card size ONLY (not UI zoom)
        monkeypatch.setattr(QApplication, "widgetAt", staticmethod(lambda _pos: win.workspace.cards_scroll))
        win.dispatch_zoom("in", use_pointer=True)
        assert win.workspace.thumb_scale() > 1.0
        assert abs(win.config.ui_zoom - 1.0) < 0.01
        assert "Workspace" in win.zoom_badge.text()

        # 5) Remembered across config reload
        reloaded = AppConfig.load(data_paths["root"])
        assert reloaded.explorer_thumb_scale > 1.0
        assert reloaded.workspace_thumb_scale > 1.0

        # 6) Screenshot editor zooms image ONLY
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()
        old_z = win.shot_editor.canvas._zoom
        win.dispatch_zoom("in", use_pointer=False)
        assert win.shot_editor.canvas._zoom > old_z
        assert "Image" in win.zoom_badge.text()
        win.shot_editor.close_editor()
        app.processEvents()

        # 7) Large preview zooms image ONLY
        ov = win.inspector._large_overlay
        pm = QPixmap(240, 180)
        pm.fill(Qt.GlobalColor.white)
        ov.show_preview(pm, title="Zoom Test")
        app.processEvents()
        win.dispatch_zoom("in", use_pointer=False)
        assert ov.zoom_level() > 1.0
        assert "Preview" in win.zoom_badge.text()
        win.dispatch_zoom("reset", use_pointer=False)
        assert abs(ov.zoom_level() - 1.0) < 0.01
        ov.close_overlay()
    finally:
        win.close()
        app.processEvents()
        store.close()
