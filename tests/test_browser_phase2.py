"""Tests for Phase 2 center Address/Breadcrumb Toolbar + File/Folder Browser."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMenu

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path, lib: Path, **cfg_overrides):
    app = QApplication.instance() or QApplication([])
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode="grid",
        first_run_guide_shown=True,
        **cfg_overrides,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1380, 760)
    win.show()
    app.processEvents()
    return app, win, store, data_paths


def test_scroll_reset_refresh_preserve_and_history_restore(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    folder_a = lib / "FolderA"
    folder_b = lib / "FolderB"
    folder_a.mkdir(parents=True)
    folder_b.mkdir(parents=True)
    for i in range(48):
        (folder_a / f"item_{i:02d}.txt").write_text("a", encoding="utf-8")
        (folder_b / f"doc_{i:02d}.txt").write_text("b", encoding="utf-8")

    app, win, store, _dp = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.navigate_to(folder_a)
        app.processEvents()
        exp.grid.doItemsLayout()
        sb = exp.grid.verticalScrollBar()
        assert sb.maximum() > 0
        target_scroll = max(1, sb.maximum() // 2)
        sb.setValue(target_scroll)
        app.processEvents()
        saved_a = sb.value()
        assert saved_a > 0

        # Refresh preserves current scroll position
        exp.refresh()
        app.processEvents()
        assert abs(exp.grid.verticalScrollBar().value() - saved_a) <= 2

        # Fresh navigation to a different folder resets scroll to 0
        exp.navigate_to(folder_b)
        app.processEvents()
        assert exp.grid.verticalScrollBar().value() == 0

        # Scroll FolderB too, then test Back -> restores FolderA scroll, Forward -> restores FolderB scroll
        exp.grid.doItemsLayout()
        sb_b = exp.grid.verticalScrollBar()
        assert sb_b.maximum() > 0
        sb_b.setValue(min(sb_b.maximum(), 140))
        app.processEvents()
        saved_b = sb_b.value()

        win.nav_back()
        app.processEvents()
        assert Path(exp.current_folder) == folder_a
        assert abs(exp.grid.verticalScrollBar().value() - saved_a) <= 4

        win.nav_forward()
        app.processEvents()
        assert Path(exp.current_folder) == folder_b
        assert abs(exp.grid.verticalScrollBar().value() - saved_b) <= 4
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_breadcrumb_priority_overflow_and_address_bar_edit(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    deep = lib / "AlphaParent" / "BetaParent" / "GammaParent" / "CurrentTargetFolder"
    deep.mkdir(parents=True)
    (deep / "one.txt").write_text("1", encoding="utf-8")

    app, win, store, _dp = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.navigate_to(deep)
        app.processEvents()

        # Full untruncated path in crumb container tooltip
        assert str(deep) in exp.crumb_widget.toolTip()

        # Narrow address bar: collapses ancestors to "…" while prioritizing full current folder name
        exp.addr_stack.setFixedWidth(340)
        app.processEvents()
        exp._render_breadcrumbs_fit()
        texts = []
        ell_btn = None
        for i in range(exp.crumb_buttons_layout.count()):
            w = exp.crumb_buttons_layout.itemAt(i).widget()
            if w is not None and hasattr(w, "text"):
                t = w.text()
                texts.append(t)
                if t == "…":
                    ell_btn = w
        assert ell_btn is not None, texts
        assert any("CurrentTargetFolder" in t for t in texts), texts

        # Ancestor click via crumb button navigates directly
        exp.addr_stack.setFixedWidth(920)
        app.processEvents()
        exp._render_breadcrumbs_fit()
        alpha_btn = None
        for i in range(exp.crumb_buttons_layout.count()):
            w = exp.crumb_buttons_layout.itemAt(i).widget()
            if w is not None and hasattr(w, "text") and w.text() == "AlphaParent":
                alpha_btn = w
                break
        exp.addr_stack.setMinimumWidth(90)
        exp.addr_stack.setMaximumWidth(16777215)
        assert alpha_btn is not None
        alpha_btn.click()
        app.processEvents()
        assert Path(exp.current_folder) == lib / "AlphaParent"

        # Editable address bar via Ctrl+L / Alt+D, quoted path trim, invalid path guard, Esc focus restore
        statuses: list[str] = []
        exp.status_message.connect(statuses.append)

        win._on_alt_d_shortcut()
        app.processEvents()
        assert exp.addr_stack.currentIndex() == 1
        assert exp.path_edit.selectedText() != ""

        # Quoted valid path navigates cleanly
        exp.path_edit.setText(f'  "{deep}"  ')
        exp._commit_path_edit()
        app.processEvents()
        assert Path(exp.current_folder) == deep
        assert exp.addr_stack.currentIndex() == 0

        # Invalid path shows error message and keeps current folder intact
        nonexistent = tmp_path / "NO_SUCH_FOLDER_XYZ"
        exp._show_path_editor()
        exp.path_edit.setText(str(nonexistent))
        exp._commit_path_edit()
        app.processEvents()
        assert Path(exp.current_folder) == deep
        assert exp.grid.count() == 1
        assert any("not found" in s.lower() or "unreachable" in s.lower() for s in statuses), statuses

        # Esc cancels edit and restores focus to active browser view
        exp._show_path_editor()
        app.processEvents()
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        exp.eventFilter(exp.path_edit, esc)
        app.processEvents()
        assert exp.addr_stack.currentIndex() == 0
        assert exp.grid.hasFocus() or QApplication.focusWidget() is exp.grid
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_nav_shortcuts_focus_isolation_sort_view_and_zoom(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    sub = lib / "SubFolder"
    zdir = lib / "ZDir"
    sub.mkdir(parents=True)
    zdir.mkdir(parents=True)
    f_small = sub / "b_small.txt"
    f_big = sub / "a_big.png"
    f_small.write_text("hi", encoding="utf-8")
    f_big.write_bytes(b"X" * 4096)
    old_t = time.time() - 10000
    os.utime(f_small, (old_t, old_t))

    app, win, store, data_paths = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.navigate_to(sub)
        app.processEvents()

        # Backspace goes Up when grid is focused
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        bs = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier)
        assert exp.eventFilter(exp.grid, bs) is True
        app.processEvents()
        assert Path(exp.current_folder) == lib

        # Backspace inside search_edit must NOT trigger explorer go_up
        exp.navigate_to(sub)
        exp.search_edit.setFocus(Qt.FocusReason.MouseFocusReason)
        exp.search_edit.setText("abc")
        app.processEvents()
        assert exp.eventFilter(exp.search_edit, bs) is False
        assert Path(exp.current_folder) == sub
        exp.search_edit.clear()

        # Sort menu actions + Ascending/Descending + Folders First + persistence
        menu = QMenu(exp)
        exp.populate_sort_menu(menu)
        action_texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert "Name" in action_texts
        assert "Date Modified" in action_texts
        assert "Type" in action_texts
        assert "Size" in action_texts
        assert "Workspace Status" in action_texts
        assert "Ascending" in action_texts
        assert "Descending" in action_texts
        assert "Folders First" in action_texts

        exp.set_sort(field="size", descending=True, folders_first=True)
        app.processEvents()
        assert "Size" in exp.sort_btn.toolTip()
        assert exp.sort_btn.property("sortDirection") == "desc"
        reloaded = AppConfig.load(data_paths["root"])
        assert reloaded.explorer_sort_field == "size"
        assert reloaded.explorer_sort_desc is True
        assert reloaded.explorer_folders_first is True

        # Folders First off mixes folders with files in parent folder
        exp.navigate_to(lib)
        exp.set_sort(field="name", descending=False, folders_first=False)
        app.processEvents()
        assert exp.sort_btn.property("foldersFirst") is False
        assert "mixed" in exp.sort_btn.toolTip().lower()
        exp.set_sort(field="name", descending=False, folders_first=True)

        # View mode switching preserves selection + persists in AppConfig
        exp.navigate_to(sub)
        app.processEvents()
        it_big = exp._grid_by_path[str(f_big)]
        it_big.setSelected(True)
        app.processEvents()
        assert exp.selected_file_paths() == [f_big]

        exp.set_view_mode("list")
        app.processEvents()
        assert exp.view_mode == "list"
        assert exp.selected_file_paths() == [f_big]
        assert AppConfig.load(data_paths["root"]).view_mode == "list"

        exp.set_view_mode("grid")
        app.processEvents()
        assert exp.view_mode == "grid"
        assert exp.selected_file_paths() == [f_big]
        assert AppConfig.load(data_paths["root"]).view_mode == "grid"

        # Zoom bounds (min/default/max) keep uniform geometry & zero negative/tiny label height
        exp.set_thumb_scale(0.1)
        assert abs(exp.thumb_scale() - 0.65) < 0.01
        m_min = exp.grid_delegate.card_metrics()
        assert m_min["label_h"] >= 34
        assert m_min["cell_h"] >= m_min["thumb_h"] + m_min["label_h"]

        exp.set_thumb_scale(5.0)
        assert abs(exp.thumb_scale() - 1.9) < 0.01
        m_max = exp.grid_delegate.card_metrics()
        assert m_max["label_h"] >= 42
        assert m_max["cell_w"] > m_min["cell_w"]

        # Focused grid zoom via Ctrl++ / Ctrl+0 works even when cursor is elsewhere
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)
        exp.set_thumb_scale(1.0)
        app.processEvents()
        assert win.dispatch_zoom("in", use_pointer=False) == "files"
        assert exp.thumb_scale() > 1.0
        assert win.dispatch_zoom("reset", use_pointer=False) == "files"
        assert abs(exp.thumb_scale() - 1.0) < 0.01
        assert abs(AppConfig.load(data_paths["root"]).explorer_thumb_scale - 1.0) < 0.01
    finally:
        win.close()
        app.processEvents()
        store.close()
