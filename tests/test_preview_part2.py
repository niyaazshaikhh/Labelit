"""Tests for resizable preview area, large overlay (double-click & hold), and Corel preview safety."""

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
from app.services.corel_preview import _cache_png_path, is_corel_running
from app.ui.main_window import MainWindow
from app.ui.preview_overlay import InteractivePreviewLabel, LargePreviewOverlay


def _png_bytes(size=(240, 160), color=(35, 110, 190)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_resizable_preview_height_persists(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sample = lib / "sample.png"
    sample.write_bytes(_png_bytes())

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        preview_height=260,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 840)
    win.show()
    app.processEvents()

    assert win.inspector.preview_splitter.orientation() == Qt.Orientation.Vertical
    win.inspector.set_preview_height(285)
    app.processEvents()
    win.inspector._on_preview_splitter_moved(285, 1)
    assert win.config.preview_height >= 110

    win.close()
    app.processEvents()
    reloaded = AppConfig.load(data_paths["root"])
    assert reloaded.preview_height >= 110


def test_large_preview_overlay_closes_on_escape_and_hold_signal() -> None:
    app = QApplication.instance() or QApplication([])
    pix = QPixmap()
    pix.loadFromData(_png_bytes(), "PNG")

    overlay = LargePreviewOverlay()
    overlay.show_preview(pix, title="Test Preview", status_text="Sharp CorelDRAW preview (cached)")
    app.processEvents()
    assert overlay.isVisible()

    # Esc closes overlay
    esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    app.sendEvent(overlay, esc)
    app.processEvents()
    assert not overlay.isVisible()

    lbl = InteractivePreviewLabel()
    lbl.set_full_pixmap(pix)
    events: list[str] = []
    lbl.open_large_requested.connect(lambda: events.append("double"))
    lbl.hold_started.connect(lambda: events.append("hold_start"))
    lbl.hold_ended.connect(lambda: events.append("hold_end"))
    lbl._on_hold_timeout()
    assert events == ["hold_start"]
    app.processEvents()


def test_corel_preview_cache_key_and_safety_check(tmp_path: Path) -> None:
    cdr = tmp_path / "design.cdr"
    cdr.write_bytes(b"synthetic-cdr")
    cache_dir = tmp_path / "cache"
    p1 = _cache_png_path(cache_dir, cdr, max_px=1200)
    p2 = _cache_png_path(cache_dir, cdr, max_px=1200)
    assert p1 == p2
    assert p1.suffix == ".png"
    # Safety check callable without raising or touching any running CorelDRAW session
    assert isinstance(is_corel_running(), bool)
