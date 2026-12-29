"""Tests for Phase 5 Safe CRUD, Clipboard, Context Menu, Workspace Sync & Drag-Out."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QMimeData, Qt, QUrl
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMenu

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.explorer_pane import _ROLE_IS_CUT, _ROLE_STATUS, _make_drag_badge_pixmap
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


def test_context_menu_preserves_multiselect_and_protected_guards(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "alpha.cdr"
    f2 = lib / "beta.cdr"
    f3 = lib / "gamma.cdr"
    for p in (f1, f2, f3):
        p.write_bytes(b"synth")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp._select_row_set({0, 1}, current=0)
        assert len(exp._selected_rows_set()) == 2

        # Build item context menu for multi-selection (must preserve 2 selected items!)
        menu = QMenu(exp)
        exp._build_item_context_menu(menu)
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert any("Add to Workspace" in t for t in labels)
        assert any("Cut" in t for t in labels)
        assert any("Copy Path" in t for t in labels)
        assert any("Delete (Recycle Bin)" in t for t in labels)
        assert len(exp._selected_rows_set()) == 2

        # Empty-area menu contains New Folder, Sort by, View, Select All, Refresh
        empty_menu = QMenu(exp)
        exp._build_empty_context_menu(empty_menu)
        empty_labels = [a.text() for a in empty_menu.actions() if not a.isSeparator()]
        assert any("New Folder" in t for t in empty_labels)
        assert any("Sort by" in t for t in empty_labels)
        assert any("Refresh" in t for t in empty_labels)

        # Protected system path guard disables mutating actions on C:\
        exp.navigate_to("C:\\")
        exp.wait_for_load(2000)
        pm = QMenu(exp)
        exp._build_empty_context_menu(pm)
        nf_act = next(a for a in pm.actions() if "New Folder" in a.text())
        assert nf_act.isEnabled() is False
        assert exp.create_new_folder() is None
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_inline_rename_stem_only_validation_and_new_folder(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    sub = lib / "Projects"
    sub.mkdir(parents=True)
    f_svg = lib / "01-portfolio-cover.svg"
    f_svg.write_text("<svg/>", encoding="utf-8")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)

        # File rename pre-selects STEM ONLY (excluding .svg)
        assert exp.begin_inline_rename(f_svg) is True
        assert exp._rename_edit is not None
        assert exp._rename_edit.selectedText() == "01-portfolio-cover"

        # Invalid Windows name keeps editor open and rejects commit
        exp._rename_edit.setText("bad:name.svg")
        exp._commit_inline_rename()
        assert exp.is_renaming() is True
        assert f_svg.exists()

        # Valid commit renames on disk + undo restores original name
        exp._rename_edit.setText("renamed-cover.svg")
        exp._commit_inline_rename()
        assert not exp.is_renaming()
        renamed = lib / "renamed-cover.svg"
        assert renamed.exists() and not f_svg.exists()

        assert exp.undo_last_action() is True
        exp.wait_for_load(2000)
        assert f_svg.exists() and not renamed.exists()

        # Folder rename pre-selects FULL name
        assert exp.begin_inline_rename(sub) is True
        assert exp._rename_edit.selectedText() == "Projects"
        exp.cancel_inline_rename()
        assert not exp.is_renaming()

        # Ctrl+Shift+N creates "New Folder" and auto-enters inline rename
        created = exp.create_new_folder()
        assert created is not None and created.is_dir()
        assert exp.wait_for_load(2000) is True
        assert exp.is_renaming() is True
        exp.cancel_inline_rename()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_delete_cut_paste_collision_undo_and_workspace_sync(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    dst = lib / "Dest"
    lib.mkdir()
    dst.mkdir()
    f1 = lib / "cover_a.cdr"
    f2 = lib / "cover_b.cdr"
    f1.write_bytes(b"aaa")
    f2.write_bytes(b"bbb")

    app, win, store = _make_win(tmp_path, lib)
    try:
        exp = win.explorer
        exp.grid.setFocus(Qt.FocusReason.MouseFocusReason)

        # 1) Safe Delete requires confirm + Recycle Bin helper (mocked — never touches real bin)
        exp._select_path_if_present(f1)
        called_bin: list[Path] = []
        exp._recycle_bin_fn = lambda p: (called_bin.append(p) or (True, f"Moved '{p.name}' to Recycle Bin"))
        with patch("app.ui.dialog_base.ask_confirm", return_value=False):
            assert exp.delete_selected(permanent=False) == 0
            assert called_bin == []
        with patch("app.ui.dialog_base.ask_confirm", return_value=True):
            assert exp.delete_selected(permanent=False) == 1
            assert called_bin == [f1]

        # 2) Ctrl+X sets dimmed Cut role (0.50); Esc clears Cut state
        exp._select_path_if_present(f1)
        assert exp.copy_selected_to_clipboard(is_cut=True) == 1
        assert exp._grid_by_path[str(f1)].data(_ROLE_IS_CUT) is True
        win._on_escape()
        app.processEvents()
        assert exp._grid_by_path[str(f1)].data(_ROLE_IS_CUT) is False

        # 3) Copy + Paste collision auto-renames (never silently overwrites)
        exp._select_path_if_present(f1)
        assert exp.copy_selected_to_clipboard(is_cut=False) == 1
        assert exp.paste_from_clipboard(lib) == 1
        assert (lib / "cover_a (2).cdr").exists()

        # 4) Ctrl+Shift+C copies path text
        exp._select_path_if_present(f1)
        assert exp.copy_selected_paths_text() == 1
        assert QApplication.clipboard().text() == str(f1)

        # 5) Focus-scoped Ctrl+Z does NOT hijack Note editor
        note = win.workspace_inspector.note_edit
        note.setFocus(Qt.FocusReason.MouseFocusReason)
        exp._push_undo({"kind": "mkdir", "path": str(dst)})
        win._undo_last_edit()
        assert len(exp._undo_stack) == 1  # untouched because note had focus!
        exp._undo_stack.clear()

        # 6) Workspace Add/Remove updates grid yellow dot badge & status bar count live
        win._on_explorer_ws_add([f1])
        app.processEvents()
        assert exp._grid_by_path[str(f1)].data(_ROLE_STATUS) == "in_progress"
        assert "Workspace 1: 1" in win.count_label.text()

        # Remove via tray store / handler updates dot badge immediately
        win._on_explorer_ws_remove([f1])
        app.processEvents()
        assert exp._grid_by_path[str(f1)].data(_ROLE_STATUS) == "unlabeled"
        assert "Workspace 1: 0" in win.count_label.text()

        # 7) Multi-select drag count badge pixmap renders cleanly
        pm_multi = _make_drag_badge_pixmap([str(f1), str(f2)])
        assert not pm_multi.isNull() and pm_multi.width() >= 68
    finally:
        win.close()
        app.processEvents()
        store.close()
