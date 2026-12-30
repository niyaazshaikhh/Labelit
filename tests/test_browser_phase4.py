"""Tests for Phase 4 Async Thumbnails, Isolated Pools, Scoped Search & Resilient States."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_nav import is_drive_root, is_protected_system_path
from app.ui.explorer_pane import _FALLBACK_BADGE_COLORS, _ROLE_EXT, _ROLE_HAS_PREVIEW
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path, lib: Path, view_mode: str = "grid"):
    app = QApplication.instance() or QApplication([])
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode=view_mode,
        first_run_guide_shown=True,
    )
    store = DataStore(dp["db_path"], lib)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 780)
    win.show()
    app.processEvents()
    win.explorer.wait_for_load(3000)
    return app, win, store


def test_async_stale_discard_timeout_retry_and_local_isolation(tmp_path: Path) -> None:
    lib_fast = tmp_path / "LocalFast"
    lib_slow = tmp_path / "SlowShare"
    lib_fast.mkdir()
    lib_slow.mkdir()
    (lib_fast / "fast.cdr").write_bytes(b"cdr")

    app, win, store = _make_win(tmp_path, lib_fast)
    try:
        exp = win.explorer
        exp._network_roots = set()
        exp._local_load_timeout_ms = 220
        exp._net_load_timeout_ms = 220
        exp._loading_delay_ms = 20

        release_slow = threading.Event()
        slow_calls = {"n": 0}

        def controlled_loader(folder: str, _show_hidden: bool):
            p = Path(folder)
            if p == lib_slow:
                slow_calls["n"] += 1
                if slow_calls["n"] == 1:
                    release_slow.wait(timeout=1.5)
                    return ([{"path": p / "stale.txt", "name": "stale.txt", "is_dir": False, "ext": ".txt", "size": 1, "mtime": 0.0, "status": "unlabeled"}], "", "")
                return ([{"path": p / "recovered.txt", "name": "recovered.txt", "is_dir": False, "ext": ".txt", "size": 2, "mtime": 0.0, "status": "unlabeled"}], "", "")
            return ([{"path": p / "fast.cdr", "name": "fast.cdr", "is_dir": False, "ext": ".cdr", "size": 3, "mtime": 0.0, "status": "unlabeled"}], "", "")

        exp._custom_dir_loader = controlled_loader

        # 1) Rapid switch away from slow folder discards stale response via _dir_gen
        exp.navigate_to(lib_slow)
        app.processEvents()
        exp.navigate_to(lib_fast)
        assert exp.wait_for_load(2000) is True
        release_slow.set()
        time.sleep(0.05)
        app.processEvents()
        assert Path(exp.current_folder) == lib_fast
        assert str(lib_fast / "fast.cdr") in exp._grid_by_path
        assert str(lib_slow / "stale.txt") not in exp._grid_by_path

        # 2) Hung network/UNC path times out cleanly -> Offline state + Retry button
        release_slow.clear()
        slow_calls["n"] = 0
        # Force lib_slow to be treated on network pool via custom timeout test
        exp._dir_net_pool.waitForDone(500)
        exp.navigate_to(lib_slow)
        # Pump until timeout fires
        deadline = time.monotonic() + 1.0
        while exp._dir_loading and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert exp._state_kind == "offline"
        assert exp.state_retry_btn.isVisible() is True
        assert "unreachable" in exp.empty_label.text().lower() or "timed out" in exp.empty_label.text().lower()

        # 3) Clicking Retry recovers cleanly
        exp.state_retry_btn.click()
        assert exp.wait_for_load(2000) is True
        assert str(lib_slow / "recovered.txt") in exp._grid_by_path
        release_slow.set()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_state_views_scoped_search_cap_and_ctrl_f_routing(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    empty_dir = lib / "EmptyDir"
    sub = lib / "DeepSub"
    empty_dir.mkdir(parents=True)
    sub.mkdir(parents=True)
    (lib / "top_item.cdr").write_bytes(b"cdr")
    for i in range(8):
        (sub / f"match_{i:02d}.pdf").write_bytes(b"pdf")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer

        # 1) Empty folder state view
        exp.navigate_to(empty_dir)
        assert exp.wait_for_load(2000) is True
        assert exp._state_kind == "empty"
        assert exp.view_stack.currentIndex() == 2

        # 2) Access denied state view
        def denied_loader(_folder: str, _show_hidden: bool):
            raise PermissionError("Access is denied")

        exp._custom_dir_loader = denied_loader
        exp.refresh()
        assert exp.wait_for_load(2000) is True
        assert exp._state_kind == "denied"
        assert exp.state_retry_btn.isVisible() is True
        exp._custom_dir_loader = None

        # 3) Drive root defaults to "This folder" scope
        exp.navigate_to("C:\\")
        assert exp.search_scope() == "this"
        assert "This folder" in exp.search_scope_btn.text()

        # 4) User folder defaults to "Subfolders" scope; no-matches offers Clear Search + Search Subfolders in This folder mode
        exp.navigate_to(lib)
        assert exp.wait_for_load(2000) is True
        assert exp.search_scope() == "subfolders"

        exp.set_search_scope("this")
        exp.search_edit.setText("match_")
        app.processEvents()
        assert exp._state_kind == "no_matches"
        assert exp.state_clear_search_btn.isVisible() is True
        assert exp.state_search_sub_btn.isVisible() is True

        # Clicking "Search Subfolders" with cap triggers truncation notice banner
        exp._search_max_results = 3
        exp.state_search_sub_btn.click()
        deadline = time.monotonic() + 2.0
        while (exp._search_active or exp._search_results is None) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert exp.search_scope() == "subfolders"
        assert exp.search_cap_label.isVisible() is True
        assert "refine query" in exp.search_cap_label.text().lower()

        # Clearing search cancels/hides cap banner
        exp.state_clear_search_btn.click()
        app.processEvents()
        assert exp.search_edit.text() == ""
        assert exp.search_cap_label.isVisible() is False

        # 5) Ctrl+F routing: grid focused -> search_edit; nav_pane.tree focused -> left tree inline filter
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        ev_f = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert exp.eventFilter(exp.grid, ev_f) is True
        assert exp.search_edit.hasFocus() or QApplication.focusWidget() is exp.search_edit

        win.nav_pane.tree.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        win._open_search()
        app.processEvents()
        assert win.nav_pane.is_filter_open() is True
        win.nav_pane.close_inline_filter()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_fallback_badges_protected_paths_and_clean_shutdown(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    for name in ("cover.cdr", "spec.pdf", "bundle.zip"):
        (lib / name).write_bytes(b"synth")

    # Protected system path helper
    assert is_drive_root("C:\\") is True
    assert is_protected_system_path("C:\\") is True
    assert is_protected_system_path("C:\\Windows") is True
    assert is_protected_system_path("C:\\Program Files") is True
    assert is_protected_system_path("C:\\PerfLogs") is True
    assert is_protected_system_path(str(lib)) is False

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        assert exp.grid.count() == 3
        for ext in (".cdr", ".pdf", ".zip"):
            assert ext in _FALLBACK_BADGE_COLORS
        it_pdf = exp._grid_by_path[str(lib / "spec.pdf")]
        assert it_pdf.data(_ROLE_EXT) == ".pdf"
        assert it_pdf.data(_ROLE_HAS_PREVIEW) is False

        # Verify isolated network pool exists on ThumbnailService
        assert hasattr(win.thumbnails, "_net_pool")
        assert win.thumbnails._net_pool is not win.thumbnails._pool

        # Trigger in-flight async work and shut down cleanly without hanging or crashing
        slow_gate = threading.Event()

        def slow_shutdown_loader(_f: str, _h: bool):
            slow_gate.wait(timeout=0.4)
            return ([], "", "")

        exp._custom_dir_loader = slow_shutdown_loader
        exp.refresh()
        app.processEvents()
        exp.shutdown()
        slow_gate.set()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_smooth_wheel_scroll_and_unified_search_scope_chip(tmp_path: Path) -> None:
    lib = tmp_path / "Skydive"
    lib.mkdir()
    for i in range(60):
        (lib / f"item_{i:02d}.txt").write_text("x", encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib, view_mode="grid")
    try:
        exp = win.explorer
        assert exp.wait_for_load(2500) is True
        exp.grid.doItemsLayout()
        app.processEvents()

        # 1) Unified search group hosts both search_edit and steady-width scope chip
        assert exp.search_group.isAncestorOf(exp.search_edit)
        assert exp.search_group.isAncestorOf(exp.search_scope_btn)
        assert exp.search_scope_btn.text() == "+ Subfolders"
        w_sub = exp.search_scope_btn.width()
        exp.set_search_scope("this")
        app.processEvents()
        assert exp.search_scope_btn.text() == "This folder"
        assert exp.search_scope_btn.width() == w_sub
        exp.set_search_scope("subfolders")
        app.processEvents()
        assert "includes all subfolders" in exp.search_scope_btn.toolTip().lower()

        # 2) Notched mouse wheel glides smoothly (incremental, not instant jump)
        grid = exp.grid
        sb = grid.verticalScrollBar()
        assert sb.maximum() > 100
        sb.setValue(0)
        ev = QWheelEvent(
            QPointF(40, 40),
            QPointF(40, 40),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        grid.wheelEvent(ev)
        assert grid._smooth_scroll._timer.isActive() is True
        assert sb.value() == 0
        # Advance ticks -> moves smoothly toward 68px target
        grid._smooth_scroll._tick()
        first = sb.value()
        assert 0 < first < 68
        for _ in range(40):
            if not grid._smooth_scroll._timer.isActive():
                break
            grid._smooth_scroll._tick()
        assert sb.value() == 68
        assert grid._smooth_scroll._timer.isActive() is False

        # 3) High-res trackpad pixelDelta applies 1:1 immediately
        ev_tp = QWheelEvent(
            QPointF(40, 40),
            QPointF(40, 40),
            QPoint(0, -25),
            QPoint(0, -25),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        grid.wheelEvent(ev_tp)
        assert sb.value() == 93
        assert grid._smooth_scroll._timer.isActive() is False

        # 4) Ctrl+Wheel passes through (does not start smooth scroll)
        ev_ctrl = QWheelEvent(
            QPointF(40, 40),
            QPointF(40, 40),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        assert grid._smooth_scroll.handle_wheel(ev_ctrl) is False

        # 5) Table view also supports smooth wheel scrolling and cleans up on shutdown
        exp.set_view_mode("list")
        app.processEvents()
        tbl = exp.table
        tsb = tbl.verticalScrollBar()
        assert tsb.maximum() > 50
        tsb.setValue(0)
        tbl.wheelEvent(ev)
        assert tbl._smooth_scroll._timer.isActive() is True
        exp.shutdown()
        assert tbl._smooth_scroll._timer.isActive() is False
        assert grid._smooth_scroll._timer.isActive() is False
    finally:
        win.close()
        app.processEvents()
        store.close()
