"""Phase 4 performance, lazy-import, caching, and zero-jank startup budget tests."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services import thumbnails, win_nav
from app.ui.main_window import MainWindow


def test_get_network_drive_roots_ttl_cache_returns_copies() -> None:
    win_nav._NET_ROOTS_CACHE = None
    sentinel = "__labelit_sentinel__:\\"
    roots1 = win_nav.get_network_drive_roots(force_refresh=True)
    roots1.add(sentinel)
    # Mutating caller copy must not poison the cached set
    roots2 = win_nav.get_network_drive_roots()
    assert sentinel not in roots2


def test_thumbnail_cache_key_normalized_and_mkdir_once(tmp_path: Path) -> None:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage

    img = QImage(4, 4, QImage.Format.Format_RGBA8888)
    img.fill(0xFF0078D4)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")

    p = tmp_path / "Sample.PNG"
    p.write_bytes(bytes(buf.data()))
    upper = Path(str(p).upper())
    k1 = thumbnails._cache_key(p, 128)
    k2 = thumbnails._cache_key(upper, 128)
    assert k1 == k2

    cache_dir = tmp_path / "thumb_cache"
    thumbnails._ENSURED_CACHE_DIRS.discard(str(cache_dir))
    _fmt, png_bytes = thumbnails.load_or_generate_thumbnail(p, cache_dir, size=128)
    assert png_bytes
    assert str(cache_dir) in thumbnails._ENSURED_CACHE_DIRS
    assert cache_dir.is_dir()


def test_count_workspace_items_matches_list_without_loading_records(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "cnt.sqlite", tmp_path)
    try:
        ws_id = st.get_active_workspace_id()
        for i in range(10):
            f = tmp_path / f"f_{i}.cdr"
            f.write_bytes(b"RIFF")
            st.add_workspace_file(f, workspace_id=ws_id)
        sql_log: list[str] = []
        st.conn.set_trace_callback(sql_log.append)
        count = st.count_workspace_items(ws_id)
        st.conn.set_trace_callback(None)
        assert count == 10
        assert len(sql_log) == 1
        assert "COUNT(*)" in sql_log[0].upper()
    finally:
        st.close()


def test_startup_stays_lazy_and_within_budget(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    for i in range(5):
        (lib / f"img_{i}.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    t0 = time.perf_counter()
    win = MainWindow(cfg, paths, store)
    init_ms = (time.perf_counter() - t0) * 1000
    try:
        # Heavy optional modules must remain lazy until explicitly opened
        for heavy in (
            "PIL",
            "fitz",
            "app.services.prompt_export",
            "app.services.workflow_export",
            "app.services.bundle_export",
            "app.ui.save_prompt_dialog",
            "app.ui.label_editor_dialog",
        ):
            assert heavy not in sys.modules, f"{heavy} should stay lazy at startup"

        t1 = time.perf_counter()
        win.show()
        app.processEvents()
        show_ms = (time.perf_counter() - t1) * 1000

        # Generous CI-safe ceiling (catches accidental blocking I/O or eager heavy init)
        assert init_ms < 5000, f"MainWindow init too slow: {init_ms:.1f} ms"
        assert show_ms < 2000, f"show()+processEvents too slow: {show_ms:.1f} ms"

        # _update_counts uses fast count_workspace_items (not list_workspace_items)
        called = {"list": 0, "count": 0}
        orig_list = store.list_workspace_items
        orig_count = store.count_workspace_items
        store.list_workspace_items = lambda *a, **kw: (called.__setitem__("list", called["list"] + 1) or orig_list(*a, **kw))
        store.count_workspace_items = lambda *a, **kw: (called.__setitem__("count", called["count"] + 1) or orig_count(*a, **kw))
        try:
            win._update_counts(0)
        finally:
            store.list_workspace_items = orig_list
            store.count_workspace_items = orig_count
        assert called["count"] == 1
        assert called["list"] == 0
    finally:
        win.close()
