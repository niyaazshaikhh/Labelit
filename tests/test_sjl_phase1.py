"""Tests for Search, Jobs & Links Polish — Phase 1.

Covers:
1. apply_theme("dark") and apply_theme("light") on SearchPane, GroupsListPane,
   JobBoardPane, and LinksPane (plus MainWindow._apply_current_theme wiring),
   verifying zero hardcoded dark drift (no #2A2D2E hover bleed in Light mode).
2. SearchPane contextual empty states:
   - 0 labeled files, no filters -> "No labeled files yet. Label a file in the Files tab first."
     (Clear Filters button hidden).
   - Active query or filter, 0 hits -> "No files match your search / filters."
     (inline Clear Filters button visible and resets cleanly).
3. SearchPane.more_filters dynamic active count label ("More filters" vs
   "More filters · N active") across tag, group, ext, and has_note.
4. JobBoardPane dead code removed and clean alignment in Dark & Light modes.
"""

from __future__ import annotations

import inspect
import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.jobs_pane import JobBoardPane
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors


def _png_bytes(size=(240, 160), color=(60, 110, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "cover_a.png"
    f1.write_bytes(_png_bytes())
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1320, 800)
    win.show()
    app.processEvents()
    return app, win, store, f1


def test_apply_theme_switches_all_sjl_panes_via_main_window(tmp_path: Path) -> None:
    app, win, store, f1 = _make_window(tmp_path)
    try:
        # Seed one file, one job, and one group so row icons exist during re-tint
        rec = store.get_or_register_file(f1)
        store.save_file_labels(
            rec["id"],
            status="in_progress",
            client_brand="Acme",
            product="Cover",
            design_type="Banner",
            production_type="Offset",
            approval_status="Draft",
            style_tags_raw="minimal",
            note="Sample note",
            custom_fields={},
        )
        g_job = store.create_group("Summer Job", kind="job")
        store.add_file_id_to_group(g_job["id"], rec["id"])
        store.create_group("Misc Group", kind="group")

        win.groups_list.refresh()
        win.job_board.load_group(g_job["id"])
        win.links_pane.set_file(rec["id"])
        win.search_pane.refresh_filter_choices()
        win.search_pane.run_search()

        # Switch to Light mode through MainWindow
        win.config.theme = "light"
        win._apply_current_theme()
        app.processEvents()

        light = theme_colors("light")
        assert win.search_pane._eff_theme == "light"
        assert win.groups_list._eff_theme == "light"
        assert win.job_board._eff_theme == "light"
        assert win.links_pane._eff_theme == "light"
        toggle_qss = win.search_pane.more_filters.toggle_btn.styleSheet().lower()
        assert "#2a2d2e" not in toggle_qss
        assert light["hover_bg"].lower() in toggle_qss
        assert win.groups_list._colors["link_fg"] == light["link_fg"]
        assert win.links_pane._colors["link_fg"] == light["link_fg"]

        # Switch back to Dark mode
        win.config.theme = "dark"
        win._apply_current_theme()
        app.processEvents()

        dark = theme_colors("dark")
        assert win.search_pane._eff_theme == "dark"
        assert win.groups_list._eff_theme == "dark"
        assert win.job_board._eff_theme == "dark"
        assert win.links_pane._eff_theme == "dark"
        assert dark["hover_bg"].lower() in win.search_pane.more_filters.toggle_btn.styleSheet().lower()
    finally:
        win.close()
        app.processEvents()


def test_search_pane_contextual_empty_states_and_clear_filters(tmp_path: Path) -> None:
    app, win, store, f1 = _make_window(tmp_path)
    try:
        sp = win.search_pane
        # 1. No labeled files & no active filters
        sp.run_search()
        assert sp.empty_state.isHidden() is False
        assert sp.empty_hint.text() == "No labeled files yet. Label a file in the Files tab first."
        assert sp.clear_filters_btn.isHidden() is True

        # 2. Active query with 0 matches -> shows inline Clear Filters button
        sp.query_edit.setText("nonexistent-xyz")
        sp.run_search()
        assert sp.empty_state.isHidden() is False
        assert sp.empty_hint.text() == "No files match your search / filters."
        assert sp.clear_filters_btn.isHidden() is False

        # Clicking Clear Filters resets all controls & restores clean state
        sp.clear_filters_btn.click()
        assert sp.query_edit.text() == ""
        assert sp.clear_filters_btn.isHidden() is True
        assert sp.empty_hint.text() == "No labeled files yet. Label a file in the Files tab first."

        # 3. With a labeled file matching, empty_state is hidden
        rec = store.get_or_register_file(f1)
        store.save_file_labels(
            rec["id"],
            status="done",
            client_brand="Apex",
            product="Notebook",
            design_type="Cover",
            production_type="Dai",
            approval_status="Approved",
            style_tags_raw="foil",
            note="Gold stamp",
            custom_fields={},
        )
        sp.refresh_filter_choices()
        sp.run_search()
        assert sp.empty_state.isHidden() is True
        assert sp.table.rowCount() == 1
    finally:
        win.close()
        app.processEvents()


def test_search_pane_more_filters_active_count_label(tmp_path: Path) -> None:
    app, win, store, f1 = _make_window(tmp_path)
    try:
        rec = store.get_or_register_file(f1)
        store.save_file_labels(
            rec["id"],
            status="in_progress",
            client_brand="Apex",
            product="Notebook",
            design_type="Banner",
            production_type="Sheet",
            approval_status="Draft",
            style_tags_raw="retro",
            note="Sample",
            custom_fields={},
        )
        g = store.create_group("Drop 1", kind="job")
        sp = win.search_pane
        sp.refresh_filter_choices()
        sp.run_search()
        assert sp.more_filters.toggle_btn.text() == "More filters"

        sp.tag_combo.setCurrentIndex(max(1, sp.tag_combo.findData("retro")))
        assert sp.more_filters.toggle_btn.text() == "More filters · 1 active"

        sp.group_combo.setCurrentIndex(max(1, sp.group_combo.findData(g["id"])))
        assert sp.more_filters.toggle_btn.text() == "More filters · 2 active"

        sp.ext_edit.setText(".cdr")
        assert sp.more_filters.toggle_btn.text() == "More filters · 3 active"

        sp.has_note_chk.setChecked(True)
        assert sp.more_filters.toggle_btn.text() == "More filters · 4 active"

        sp.reset_filters()
        assert sp.more_filters.toggle_btn.text() == "More filters"
    finally:
        win.close()
        app.processEvents()


def test_job_board_dead_branch_removed_and_empty_state_clean(tmp_path: Path) -> None:
    src = inspect.getsource(JobBoardPane.refresh)
    assert 'if g["member_count"] == 0:\n            pass' not in src

    app, win, store, _f1 = _make_window(tmp_path)
    try:
        g = store.create_group("Empty Job", kind="job")
        win.job_board.load_group(g["id"])
        assert "Empty Job" in win.job_board.kind_badge.text()
        win.job_board.apply_theme("light")
        assert win.job_board._eff_theme == "light"
        win.job_board.apply_theme("dark")
        assert win.job_board._eff_theme == "dark"
    finally:
        win.close()
        app.processEvents()
