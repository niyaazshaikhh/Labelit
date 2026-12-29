"""Tests verifying bounded thumbnail cache, image release on close, and lazy heavy imports."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtGui import QColor, QIcon, QImage, QPixmap
from PySide6.QtWidgets import QApplication

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.preview_overlay import LargePreviewOverlay
from app.ui.screenshot_editor import ScreenshotEditorPane


def test_thumbnail_lru_cache_is_strictly_bounded(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    svc = ThumbnailService(tmp_path / "cache")
    assert svc._MAX_MEM_CACHE <= 400
    dummy = QIcon()
    for i in range(600):
        svc._store_mem_cache(f"item_{i}.cdr", dummy)
    assert len(svc._mem_cache) <= svc._MAX_MEM_CACHE
    # Most recent entry must still be present
    assert "item_599.cdr" in svc._mem_cache
    assert "item_0.cdr" not in svc._mem_cache


def test_preview_and_editor_release_images_on_close(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    img = QImage(400, 300, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    shot_path = tmp_path / "shot.png"
    assert img.save(str(shot_path), "PNG")

    # LargePreviewOverlay releases full pixmap immediately on close
    ov = LargePreviewOverlay()
    ov.show_preview(QPixmap.fromImage(img), title="shot.png")
    assert not ov._pixmap.isNull()
    ov.close_overlay()
    assert ov._pixmap.isNull()

    # ScreenshotEditorPane releases full canvas image + undo/redo buffers
    paths = ensure_data_layout(tmp_path / "data")
    lib = tmp_path / "lib"
    lib.mkdir()
    store = DataStore(paths["db_path"], lib)
    try:
        ed = ScreenshotEditorPane(store)
        ed.open_item("file", "f1", shot_path, "shot.png")
        assert not ed.canvas._image.isNull()
        for _ in range(65):
            ed.push_undo()
        assert len(ed._undo_stack) <= 50
        ed.release_images()
        assert ed.canvas._image.isNull()
        assert ed._undo_stack == []
        assert ed._redo_stack == []
        app.processEvents()
    finally:
        store.close()


def test_heavy_modules_are_lazy_loaded_on_startup() -> None:
    repo = Path(__file__).resolve().parents[1]
    code = (
        f"import sys; sys.path.insert(0, {str(repo)!r}); "
        "import app.ui.main_window; "
        "bad = [m for m in ('PIL', 'app.services.prompt_export', 'app.services.bundle_export', 'app.services.backup') if m in sys.modules]; "
        "print('EAGER_BAD:', bad); assert not bad"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"STDOUT={proc.stdout}\nSTDERR={proc.stderr}"
