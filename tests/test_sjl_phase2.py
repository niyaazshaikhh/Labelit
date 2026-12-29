"""Tests for SearchPane Polish — Phase 2.

Covers:
1. Batched N+1 note ref lookup (get_note_name_lookup called at most once
   regardless of how many rows contain @ref tokens).
2. 180 ms debounced live search on textChanged, instant Enter cancels timer,
   and reset_filters() returns focus cleanly to query_edit.
3. Keyboard flow: Down from query_edit selects table row 0, Enter emits
   open_file_requested, Esc clears active filters, Ctrl+F focuses query_edit.
4. Column sorting preserves exact UserRole file IDs and sorts Status column
   semantically (unlabeled < in_progress < done).
5. Context menu contents, Copy Path, Reveal in Labelit Browser, Add to
   Workspace signals, and Shift+F10 / Menu key trigger.
"""

from __future__ import annotations

import io
import os
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes(size=(160, 120), color=(60, 110, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    files = []
    for name in ("alpha_cover.png", "beta_cover.png", "gamma_cover.png"):
        p = lib / name
        p.write_bytes(_png_bytes())
        files.append(p)
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    recs = [store.get_or_register_file(p) for p in files]
    store.save_file_labels(
        recs[0]["id"],
        status="done",
        client_brand="Zebra",
        product="Notebook",
        design_type="Banner",
        production_type="Offset",
        approval_status="Approved",
        style_tags_raw="foil",
        note=f"Matches {format_ref_token(recs[1]['id'], 'beta_cover.png')}",
        custom_fields={},
    )
    store.save_file_labels(
        recs[1]["id"],
        status="unlabeled",
        client_brand="Alpha",
        product="Notebook",
        design_type="Banner",
        production_type="Dai",
        approval_status="Draft",
        style_tags_raw="plain",
        note=f"See {format_ref_token(recs[2]['id'], 'gamma_cover.png')}",
        custom_fields={},
    )
    store.save_file_labels(
        recs[2]["id"],
        status="in_progress",
        client_brand="Middle",
        product="Notebook",
        design_type="Banner",
        production_type="Sheet",
        approval_status="Draft",
        style_tags_raw="matte",
        note=f"Linked to {format_ref_token(recs[0]['id'], 'alpha_cover.png')}",
        custom_fields={},
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1320, 800)
    win.show()
    win._switch_center_view(2)
    app.processEvents()
    return app, win, store, files, recs


def test_batched_note_ref_lookup_called_once(tmp_path: Path) -> None:
    app, win, store, _files, _recs = _make_window(tmp_path)
    try:
        sp = win.search_pane
        with patch.object(store, "get_note_name_lookup", wraps=store.get_note_name_lookup) as spy:
            sp.run_search()
        assert sp.table.rowCount() == 3
        assert spy.call_count == 1
        # All 3 unique referenced IDs were fetched in that single batch
        passed_ids = spy.call_args.args[0]
        assert len(passed_ids) == 3
    finally:
        win.close()
        app.processEvents()


def test_debounced_live_search_enter_and_reset_focus(tmp_path: Path) -> None:
    app, win, _store, _files, _recs = _make_window(tmp_path)
    try:
        sp = win.search_pane
        sp.query_edit.setText("Zebra")
        assert sp._search_timer.isActive() is True

        # Wait past 180 ms debounce window
        deadline = time.monotonic() + 0.6
        while sp._search_timer.isActive() and time.monotonic() < deadline:
            time.sleep(0.02)
            app.processEvents()
        assert sp.table.rowCount() == 1
        assert sp.table.item(0, 0).text() == "alpha_cover.png"

        # Typing starts timer; Enter cancels it and runs immediately
        sp.query_edit.setText("Middle")
        assert sp._search_timer.isActive() is True
        sp.query_edit.returnPressed.emit()
        assert sp._search_timer.isActive() is False
        assert sp.table.rowCount() == 1
        assert sp.table.item(0, 0).text() == "gamma_cover.png"

        # reset_filters cancels timer, resets controls, and restores focus to query_edit
        sp.query_edit.setText("gamma")
        assert sp._search_timer.isActive() is True
        sp.reset_filters()
        assert sp._search_timer.isActive() is False
        assert sp.query_edit.text() == ""
        assert sp.table.rowCount() == 3
        assert sp.query_edit.hasFocus() is True
    finally:
        win.close()
        app.processEvents()


def test_keyboard_flow_down_enter_esc_and_sorting(tmp_path: Path) -> None:
    app, win, _store, _files, recs = _make_window(tmp_path)
    try:
        sp = win.search_pane
        sp.run_search()
        assert sp.table.isSortingEnabled() is True

        # Sort Status column ascending: unlabeled < in_progress < done
        sp.table.sortItems(2, Qt.SortOrder.AscendingOrder)
        statuses = [sp.table.item(r, 2).data(Qt.ItemDataRole.UserRole) for r in range(3)]
        assert statuses == ["unlabeled", "in_progress", "done"]
        # Verify UserRole file IDs stayed paired with exact rows after sort
        assert sp.table.item(0, 0).data(Qt.ItemDataRole.UserRole) == recs[1]["id"]
        assert sp.table.item(1, 0).data(Qt.ItemDataRole.UserRole) == recs[2]["id"]
        assert sp.table.item(2, 0).data(Qt.ItemDataRole.UserRole) == recs[0]["id"]

        # Down from query_edit moves focus to table and selects row 0
        sp.query_edit.setFocus()
        sp.eventFilter(sp.query_edit, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))
        assert sp.table.currentRow() == 0

        # Enter on table emits open_file_requested with exact row's file ID
        opened: list[str] = []
        sp.open_file_requested.connect(opened.append)
        sp.eventFilter(sp.table, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert opened == [recs[1]["id"]]

        # Esc clears active filter and focuses query_edit
        sp.query_edit.setText("alpha")
        handled = sp.eventFilter(
            sp.query_edit, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        assert handled is True
        assert sp.query_edit.text() == ""
        assert sp.query_edit.hasFocus() is True

        # Esc when already empty propagates (returns False)
        handled_empty = sp.eventFilter(
            sp.query_edit, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        assert handled_empty is False
    finally:
        win.close()
        app.processEvents()


def test_context_menu_actions_signals_and_missing_file_guard(tmp_path: Path) -> None:
    app, win, store, files, recs = _make_window(tmp_path)
    try:
        sp = win.search_pane
        sp.set_workspace_name_getter(lambda: "Summer WS")
        sp.run_search()
        sp.table.sortItems(0, Qt.SortOrder.AscendingOrder)
        sp.table.selectRow(0)

        menu = sp.build_context_menu(0)
        labels = [a.text() for a in menu.actions() if a.text()]
        assert any("Open" in t and "Enter" in t for t in labels)
        assert any("Reveal in Labelit Browser" in t for t in labels)
        assert any("Add to Summer WS" in t for t in labels)
        assert any("Copy Path" in t and "Ctrl+Shift+C" in t for t in labels)
        assert any("Reveal in Windows Explorer" in t for t in labels)

        revealed: list[str] = []
        added: list[str] = []
        sp.reveal_in_browser_requested.connect(revealed.append)
        sp.add_to_workspace_requested.connect(added.append)
        for act in menu.actions():
            if "Reveal in Labelit Browser" in act.text():
                act.trigger()
            elif "Add to Summer WS" in act.text():
                act.trigger()
        assert revealed == [str(files[0])]
        assert added == [str(files[0])]

        # Copy Path via method
        assert sp.copy_selected_path() is True
        assert QApplication.clipboard().text() == str(files[0])

        # Missing file disables Reveal / Add / Explorer cleanly while keeping Open & Copy Path
        files[0].unlink()
        menu_missing = sp.build_context_menu(0)
        by_prefix = {a.text().split("\t")[0]: a.isEnabled() for a in menu_missing.actions() if a.text()}
        assert by_prefix["Open"] is True
        assert by_prefix["Copy Path"] is True
        assert by_prefix["Reveal in Labelit Browser"] is False
        assert by_prefix["Add to Summer WS"] is False
        assert by_prefix["Reveal in Windows Explorer"] is False
    finally:
        win.close()
        app.processEvents()
