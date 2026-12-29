"""Tests for Workspaces Phase 2 Multi-Workspace Rail Management & Switching."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workspace_pane import compute_workspace_initials


def _make_win(tmp_path: Path, lib: Path, *, sidebar_visible: bool = True, sidebar_width: int = 230):
    app = QApplication.instance() or QApplication([])
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode="grid",
        ws_list_visible=sidebar_visible,
        ws_list_width=sidebar_width,
        first_run_guide_shown=True,
    )
    store = DataStore(dp["db_path"], lib)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 780)
    win.show()
    app.processEvents()
    win.explorer.wait_for_load(2500)
    return app, win, store, dp


def test_new_workspace_collision_free_monograms_and_inline_rename_sync(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "cover.cdr"
    f1.write_bytes(b"synth")

    app, win, store, _dp = _make_win(tmp_path, lib, sidebar_visible=True)
    try:
        ws = win.workspace
        store.add_workspace_file(f1, workspace_id=ws.active_workspace_id())

        # '+' creates, activates, and starts inline rename when rail expanded
        created = ws.create_new_workspace_inline(is_temp=False)
        app.processEvents()
        assert ws.active_workspace_id() == created["id"]
        assert ws.is_renaming_workspace() is True

        # Empty name rejected without closing editor
        ws._ws_rename_edit.setText("   ")
        ws._commit_ws_inline_rename()
        assert ws.is_renaming_workspace() is True

        # Valid commit updates ALL 4 surfaces immediately
        ws._ws_rename_edit.setText("Summer Covers")
        ws._commit_ws_inline_rename()
        app.processEvents()
        assert not ws.is_renaming_workspace()
        assert ws.active_workspace_name() == "Summer Covers"
        assert ws.header_label.text() == "SUMMER COVERS"
        assert win.workspace_inspector.title_edit.text() == "Summer Covers"
        assert "Summer Covers:" in win.count_label.text()
        assert win.explorer._active_ws_name == "Summer Covers"

        # Collision-free monograms for similar names (Workspace 1, Westwood, Winter)
        store.create_workspace("Westwood")
        store.create_workspace("Winter")
        all_ws = store.list_workspaces()
        initials = compute_workspace_initials(all_ws)
        assert len(set(initials.values())) == len(all_ws), initials

        # Esc cancels rename cleanly
        assert ws.begin_ws_inline_rename(created["id"]) is True
        win._on_escape()
        assert not ws.is_renaming_workspace()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_menu_duplicate_copy_clear_delete_last_guard_and_reorder(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "design.cdr"
    f1.write_bytes(b"synth")

    app, win, store, _dp = _make_win(tmp_path, lib, sidebar_visible=True)
    try:
        ws = win.workspace
        ws1_id = ws.active_workspace_id()
        store.add_workspace_file(f1, workspace_id=ws1_id)
        ws.refresh()

        # Context menu contains all Phase 2 actions; Delete disabled on last remaining workspace
        menu, _acts = ws._build_workspace_menu(ws1_id)
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert any("New Workspace" in t for t in labels)
        assert any("Duplicate Workspace" in t for t in labels)
        assert any("Copy All Paths" in t for t in labels)
        assert any("Clear References" in t for t in labels)
        del_act = next(a for a in menu.actions() if "Delete Workspace" in a.text())
        assert del_act.isEnabled() is False
        assert ws.delete_workspace_with_confirm(ws1_id) is False

        # Duplicate copies reference rows only (zero disk duplication)
        dup = ws.duplicate_workspace(ws1_id)
        assert dup is not None
        assert len(store.list_workspace_items(dup["id"])) == 1
        assert list(lib.iterdir()) == [f1]

        # Copy All Paths copies resolved disk path
        assert ws.copy_workspace_paths(dup["id"]) == 1
        assert QApplication.clipboard().text() == str(f1)

        # Clear References requires confirmation & leaves disk file untouched
        with patch("app.ui.dialog_base.ask_confirm", return_value=False):
            assert ws.clear_workspace_references_with_confirm(dup["id"]) is False
            assert len(store.list_workspace_items(dup["id"])) == 1
        with patch("app.ui.dialog_base.ask_confirm", return_value=True):
            assert ws.clear_workspace_references_with_confirm(dup["id"]) is True
            assert len(store.list_workspace_items(dup["id"])) == 0
        assert f1.exists()

        # Drag-to-reorder persists in SQLite and mirrors inside collapsed strip_layout
        ws._on_ws_reordered([dup["id"], ws1_id])
        app.processEvents()
        assert [w["id"] for w in store.list_workspaces()[:2]] == [dup["id"], ws1_id]
        ws.set_sidebar_visible(False)
        ws.refresh()
        app.processEvents()
        strip_ids = [
            ws.strip_layout.itemAt(i).widget().ws_id
            for i in range(ws.strip_layout.count())
            if ws.strip_layout.itemAt(i).widget() is not None
        ]
        assert strip_ids[:2] == [dup["id"], ws1_id]

        # Delete second workspace succeeds behind confirm & never deletes real file
        with patch("app.ui.dialog_base.ask_confirm", return_value=True):
            assert ws.delete_workspace_with_confirm(dup["id"]) is True
        assert f1.exists()
        assert len(store.list_workspaces()) == 1
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_alt_number_switching_rail_keys_and_persistence(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    app, win, store, dp = _make_win(tmp_path, lib, sidebar_visible=True, sidebar_width=240)
    try:
        ws = win.workspace
        ws1_id = ws.active_workspace_id()
        ws2 = store.create_workspace("Second WS")
        ws3 = store.create_workspace("Third WS")
        ws.refresh()
        app.processEvents()

        # Alt+2 switches to Workspace 2; ignored when note_edit has focus
        win._on_alt_workspace_shortcut(1)
        app.processEvents()
        assert ws.active_workspace_id() == ws2["id"]

        win.activateWindow()
        win.workspace_inspector.note_edit.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        assert QApplication.focusWidget() is win.workspace_inspector.note_edit
        win._on_alt_workspace_shortcut(2)
        app.processEvents()
        assert ws.active_workspace_id() == ws2["id"]  # ignored!

        # Focused ws_list F2 opens inline rename; Ctrl+Shift+N creates new workspace
        ws.ws_list.setFocus(Qt.FocusReason.MouseFocusReason)
        app.processEvents()
        ev_f2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
        assert ws.eventFilter(ws.ws_list, ev_f2) is True
        assert ws.is_renaming_workspace() is True
        ws.cancel_ws_inline_rename()

        ev_new = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_N,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        assert ws.eventFilter(ws.ws_list, ev_new) is True
        assert len(store.list_workspaces()) == 4
        ws.cancel_ws_inline_rename()

        # Rail collapse/expanded state persisted immediately in AppConfig
        ws.set_sidebar_visible(False)
        app.processEvents()
        reloaded = AppConfig.load(dp["root"])
        assert reloaded.ws_list_visible is False
        assert reloaded.ws_list_width >= 200
        assert ws1_id and ws3["id"]
    finally:
        win.close()
        app.processEvents()
        store.close()
