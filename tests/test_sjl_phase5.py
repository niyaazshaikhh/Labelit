"""Tests for LinksPane & AddLinkDialog Polish — Phase 5.

Covers:
1. Selection-aware button enablement strictly tracking real selected rows
   (disabled on None file, empty list, or placeholder tip row).
2. Remove from Job + Undo restores exact step_role; Remove Link + Undo restores
   exact link direction, type, custom_label, and note; disk files untouched.
3. Keyboard navigation (Enter, Delete, Shift+F10) and context menus across all
   3 lists safely ignoring placeholder rows.
4. Lightweight non-blocking target health cues (local missing file marked
   [missing], SMB/UNC path marked [network] without probing disk!).
5. AddLinkDialog: Down into list, Double-Click/Enter accept, live match count,
   "No matching files" row, and ok_btn disabled when nothing real is selected.
"""

from __future__ import annotations

import io
import os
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
from app.ui.links_pane import AddLinkDialog
from app.ui.main_window import MainWindow


def _png_bytes(size=(160, 120), color=(65, 115, 175)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f_main = lib / "main_cover.png"
    f_target = lib / "dai_target.png"
    f_miss = lib / "gone_file.png"
    for p in (f_main, f_target, f_miss):
        p.write_bytes(_png_bytes())
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    r_main = store.get_or_register_file(f_main)
    r_target = store.get_or_register_file(f_target)
    r_miss = store.get_or_register_file(f_miss)
    f_miss.unlink()

    g = store.create_group("Spring Drop", kind="job")
    store.add_file_id_to_group(g["id"], r_main["id"], step_role="dai")
    store.add_link("file", r_main["id"], "file", r_target["id"], "custom", custom_label="Foil Twin", note="Match border")
    store.add_link("file", r_miss["id"], "file", r_main["id"], "revision_of", note="Old copy")
    store.save_file_labels(
        r_target["id"],
        status="in_progress",
        client_brand="Apex",
        product="Notebook",
        design_type="Banner",
        production_type="Dai",
        approval_status="Draft",
        style_tags_raw="foil",
        note=f"References {format_ref_token(r_main['id'], 'main_cover.png')}",
        custom_fields={},
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1300, 800)
    win.show()
    win._switch_center_view(3)
    app.processEvents()
    return app, win, store, [f_main, f_target, f_miss], [r_main, r_target, r_miss], g


def test_button_enablement_tracks_real_rows_and_ignores_placeholders(tmp_path: Path) -> None:
    app, win, _store, _files, [r_main, _rt, _rm], _g = _make_window(tmp_path)
    try:
        lp = win.links_pane
        # None file -> all buttons disabled
        lp.set_file(None)
        assert lp.add_to_grp_btn.isEnabled() is False
        assert lp.rem_from_grp_btn.isEnabled() is False
        assert lp.add_link_btn.isEnabled() is False
        assert lp.del_link_btn.isEnabled() is False
        assert lp.open_mention_btn.isEnabled() is False
        assert lp.copy_mention_note_btn.isEnabled() is False

        # Real file loaded, nothing selected -> Add enabled, selection-dependent disabled
        lp.set_file(r_main["id"])
        assert lp.add_to_grp_btn.isEnabled() is True
        assert lp.add_link_btn.isEnabled() is True
        lp.groups_list.setCurrentItem(None)
        lp.links_list.setCurrentItem(None)
        lp.mentions_list.setCurrentItem(None)
        assert lp.rem_from_grp_btn.isEnabled() is False
        assert lp.del_link_btn.isEnabled() is False
        assert lp.open_mention_btn.isEnabled() is False
        assert lp.copy_mention_note_btn.isEnabled() is False

        # Selecting real row enables exact matching button(s)
        lp.groups_list.setCurrentRow(0)
        assert lp.rem_from_grp_btn.isEnabled() is True
        lp.links_list.setCurrentRow(0)
        assert lp.del_link_btn.isEnabled() is True
        lp.mentions_list.setCurrentRow(0)
        assert lp.open_mention_btn.isEnabled() is True
        assert lp.copy_mention_note_btn.isEnabled() is True
    finally:
        win.close()
        app.processEvents()


def test_remove_job_and_link_with_exact_undo_restore(tmp_path: Path) -> None:
    app, win, store, [f_main, _ft, _fm], [r_main, _rt, _rm], g = _make_window(tmp_path)
    try:
        lp = win.links_pane
        lp.set_file(r_main["id"])

        # Remove from Job -> Undo restores exact step_role == "dai"
        lp.groups_list.setCurrentRow(0)
        lp.rem_from_grp_btn.click()
        assert store.get_groups_for_file(r_main["id"]) == []
        assert lp.undo_banner.isHidden() is False
        assert f_main.exists() is True
        lp.undo_btn.click()
        restored_grps = store.get_groups_for_file(r_main["id"])
        assert len(restored_grps) == 1
        assert restored_grps[0]["step_role"] == "dai"
        assert lp.undo_banner.isHidden() is True

        # Remove custom outgoing link -> Undo restores exact direction, custom_label, and note
        lp.links_list.setCurrentRow(0)
        before_meta = dict(lp.links_list.item(0).data(Qt.ItemDataRole.UserRole + 1))
        lp.eventFilter(lp.links_list, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
        assert len(store.get_links_for_entity("file", r_main["id"])) == 1
        assert lp.undo_banner.isHidden() is False

        # Focus-scoped Ctrl+Z via MainWindow restores exact link metadata
        lp.links_list.setFocus()
        win._undo_last_edit()
        links_after = store.get_links_for_entity("file", r_main["id"])
        assert len(links_after) == 2
        matched = [lk for lk in links_after if lk["link_type"] == before_meta["link_type"]]
        assert len(matched) == 1
        assert matched[0]["direction"] == before_meta["direction"]
        assert matched[0]["custom_label"] == before_meta["custom_label"]
        assert matched[0]["note"] == before_meta["note"]
    finally:
        win.close()
        app.processEvents()


def test_keyboard_context_menus_and_nonblocking_health_cues(tmp_path: Path) -> None:
    app, win, _store, _files, [r_main, _rt, _rm], g = _make_window(tmp_path)
    try:
        lp = win.links_pane
        lp._net_roots = {"w:\\"}
        lp.set_file(r_main["id"])

        # Missing local file shows [missing] cue
        link_texts = [lp.links_list.item(i).text() for i in range(lp.links_list.count())]
        assert any("[missing]" in t for t in link_texts)

        # SMB path returns "network" WITHOUT calling Path.exists()
        with patch("pathlib.Path.exists") as spy_exists:
            health, tip = lp._target_health_hint(r"W:\Share\remote.cdr")
            assert health == "network"
            assert "Network" in tip
            spy_exists.assert_not_called()

        # All 3 context menus build cleanly for real rows (test before Enter switches file)
        lp.groups_list.setCurrentRow(0)
        lp.links_list.setCurrentRow(0)
        lp.mentions_list.setCurrentRow(0)
        assert any("Remove from Job" in a.text() for a in lp.build_groups_context_menu().actions() if a.text())
        assert any("Copy Path" in a.text() for a in lp.build_links_context_menu().actions() if a.text())
        assert any("Copy Note" in a.text() for a in lp.build_mentions_context_menu().actions() if a.text())

        # Enter opens selected group and mention
        opened_groups: list[str] = []
        opened_files: list[str] = []
        lp.open_group_requested.connect(opened_groups.append)
        lp.open_file_requested.connect(opened_files.append)
        lp.groups_list.setCurrentRow(0)
        lp.eventFilter(lp.groups_list, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert opened_groups == [g["id"]]

        lp.mentions_list.setCurrentRow(0)
        lp.eventFilter(lp.mentions_list, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert len(opened_files) == 1

        # Empty/placeholder row returns None context menu safely
        lp.set_file(None)
        assert lp.build_groups_context_menu() is None
        assert lp.build_links_context_menu() is None
        assert lp.build_mentions_context_menu() is None
    finally:
        win.close()
        app.processEvents()


def test_add_link_dialog_polish(tmp_path: Path) -> None:
    app, win, store, _files, [r_main, r_target, _rm], _g = _make_window(tmp_path)
    try:
        dlg = AddLinkDialog(store, r_main["id"], parent=win)
        assert "2 matching file(s)" in dlg.match_count_label.text()
        assert dlg.ok_btn.isEnabled() is True

        # Empty search yields "No matching files" row and disables ok_btn
        dlg.search_edit.setText("zzzz_nonexistent_zzz")
        assert dlg.match_count_label.text() == "0 matching file(s)"
        assert dlg.list_widget.count() == 1
        assert dlg.list_widget.item(0).text() == "No matching files"
        assert dlg.ok_btn.isEnabled() is False

        # Matching search re-enables ok_btn; Down jumps into list; Enter accepts
        dlg.search_edit.setText("dai_target")
        assert dlg.ok_btn.isEnabled() is True
        assert dlg.eventFilter(
            dlg.search_edit, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
        ) is True
        assert dlg.list_widget.currentRow() == 0
        dlg.eventFilter(
            dlg.list_widget, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        )
        assert dlg.result() == AddLinkDialog.DialogCode.Accepted
        assert dlg.target_file_id == r_target["id"]
    finally:
        win.close()
        app.processEvents()
