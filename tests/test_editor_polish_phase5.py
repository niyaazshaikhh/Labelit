"""Tests for Image / Screenshot Editor & Preview Overlay Polish — Phase 5.

Covers:
1. Click-drag pan on LargePreviewOverlay when zoomed > 1.0 (updates scrollbars,
   OpenHand -> ClosedHand -> OpenHand cursor, ignores pan at Fit, resets cleanly
   on focusOutEvent / hideEvent / close_overlay, backdrop click still closes).
2. Double-click on img_label toggles Fit (1.0) <-> 200% (2.0) with status %.
3. Home / End emit jump_requested("first" | "last") and step cleanly in
   MainWindow across both "browser" and "workspace" quick-preview sources.
4. update_pixmap() resets zoom to 1.0 and scrollbars to (0, 0) by default
   (keep_zoom=False) while honoring keep_zoom=True.
5. Dark & Light apply_theme() parity on LargePreviewOverlay.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QHideEvent, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.preview_overlay import LargePreviewOverlay
from app.ui.theme import theme_colors


def _png_bytes(size=(1400, 900), color=(40, 80, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _pix(size=(1400, 900), color=(40, 80, 140)) -> QPixmap:
    pm = QPixmap()
    pm.loadFromData(_png_bytes(size, color), "PNG")
    return pm


def _mev(etype, pos: QPointF, global_pos: QPointF, button=Qt.MouseButton.LeftButton, buttons=None):
    if buttons is None:
        buttons = button if etype != QMouseEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    return QMouseEvent(etype, pos, global_pos, button, buttons, Qt.KeyboardModifier.NoModifier)


def test_large_preview_pan_double_click_reset_and_theme() -> None:
    app = QApplication.instance() or QApplication([])
    ov = LargePreviewOverlay()
    ov.show_preview(_pix(), title="Tag Big", status_text="1400×900 px")
    app.processEvents()

    # At Fit (1.0): arrow cursor, left-press does NOT start pan
    assert ov.zoom_level() == 1.0
    assert ov.img_label.cursor().shape() == Qt.CursorShape.ArrowCursor
    ov.eventFilter(ov.img_label, _mev(QMouseEvent.Type.MouseButtonPress, QPointF(20, 20), QPointF(100, 100)))
    assert ov._panning is False

    # Double-click img_label toggles Fit (1.0) <-> 200% (2.0)
    ov.eventFilter(ov.img_label, _mev(QMouseEvent.Type.MouseButtonDblClick, QPointF(20, 20), QPointF(100, 100)))
    app.processEvents()
    assert abs(ov.zoom_level() - 2.0) < 0.01
    assert "200%" in ov.status_label.text()
    assert ov.img_label.cursor().shape() == Qt.CursorShape.OpenHandCursor

    # Click-drag pan updates horizontal & vertical scrollbars cleanly
    hb = ov.img_scroll.horizontalScrollBar()
    vb = ov.img_scroll.verticalScrollBar()
    hb.setMaximum(500)
    vb.setMaximum(400)
    hb.setValue(200)
    vb.setValue(180)
    ov.eventFilter(ov.img_label, _mev(QMouseEvent.Type.MouseButtonPress, QPointF(50, 50), QPointF(200, 200)))
    assert ov._panning is True
    assert ov.img_label.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    ov.eventFilter(
        ov.img_label,
        _mev(QMouseEvent.Type.MouseMove, QPointF(10, 20), QPointF(160, 170), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
    )
    assert hb.value() == 240
    assert vb.value() == 210
    ov.eventFilter(ov.img_label, _mev(QMouseEvent.Type.MouseButtonRelease, QPointF(10, 20), QPointF(160, 170)))
    assert ov._panning is False
    assert ov.img_label.cursor().shape() == Qt.CursorShape.OpenHandCursor

    # focusOutEvent & hideEvent abort stuck pan state
    ov._panning = True
    ov.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert ov._panning is False
    ov._panning = True
    ov.hideEvent(QHideEvent())
    assert ov._panning is False

    # update_pixmap() keeps zoom when keep_zoom=True
    ov.update_pixmap(_pix((1200, 800), (60, 120, 80)), status_text="Kept", keep_zoom=True)
    assert abs(ov.zoom_level() - 2.0) < 0.01
    assert "200%" in ov.status_label.text()

    # update_pixmap() resets zoom & scrollbars by default (keep_zoom=False)
    ov.update_pixmap(_pix((800, 1200), (140, 80, 40)), status_text="Stepped")
    assert ov.zoom_level() == 1.0
    assert hb.value() == 0
    assert vb.value() == 0
    assert ov.status_label.text() == "Stepped"

    # Double-click again from 2.0 resets back to 1.0
    ov.set_zoom(2.0)
    ov.eventFilter(ov.img_label, _mev(QMouseEvent.Type.MouseButtonDblClick, QPointF(20, 20), QPointF(100, 100)))
    assert ov.zoom_level() == 1.0

    # Theme parity (Dark & Light)
    ov.apply_theme("light")
    assert ov._eff_theme == "light"
    assert theme_colors("light")["ed_preview_card_bg"].lower() in ov.img_label.styleSheet().lower()
    ov.apply_theme("dark")
    assert ov._eff_theme == "dark"
    assert theme_colors("dark")["ed_preview_card_bg"].lower() in ov.img_label.styleSheet().lower()

    # Backdrop click closes overlay
    ov.show_preview(_pix(), title="Close Test", status_text="Test")
    app.processEvents()
    ov.mousePressEvent(_mev(QMouseEvent.Type.MouseButtonPress, QPointF(4, 4), QPointF(4, 4)))
    assert not ov.isVisible()
    ov.close_overlay()
    app.processEvents()


def test_home_end_jump_requested_in_main_window_browser_and_workspace(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    files = []
    for name, col in (("a_first.png", (200, 50, 50)), ("b_mid.png", (50, 200, 50)), ("c_last.png", (50, 50, 200))):
        p = lib / name
        p.write_bytes(_png_bytes((320, 200), col))
        files.append(p)

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws_ids = []
    for name in ("Shot A", "Shot B", "Shot C"):
        s = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes((300, 200)), title=name)
        ws_ids.append(s["workspace_id"])

    win = MainWindow(cfg, data_paths, store)
    win.resize(1300, 800)
    win.show()
    app.processEvents()
    try:
        ov = win.inspector._large_overlay

        # Signal emission test
        emitted: list[str] = []
        ov.jump_requested.connect(emitted.append)
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
        assert emitted == ["first", "last"]

        # Browser source Home / End
        win.explorer.navigate_to(str(lib))
        app.processEvents()
        for _ in range(30):
            if len(win.explorer.visible_paths()) >= 3:
                break
            import time
            time.sleep(0.05)
            app.processEvents()
        win._open_quick_preview(str(files[1]))
        assert ov.title_label.text() == "b_mid.png"
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
        assert ov.title_label.text() == "a_first.png"
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
        assert ov.title_label.text() == "c_last.png"

        # Workspace source Home / End
        win.workspace.refresh()
        app.processEvents()
        win._open_workspace_quick_preview(ws_ids[1])
        assert ov.title_label.text() == "Shot B"
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
        assert ov.title_label.text() == "Shot A"
        ov.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier))
        assert ov.title_label.text() == "Shot C"
        ov.close_overlay()
    finally:
        win.close()
        app.processEvents()
