"""Workspaces Phase 5 tests: async missing/offline validation, Locate/Retry, 3-pane Ctrl+F, header actions & reference-only context menu."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_png(path: Path, w: int = 240, h: int = 160, color: str = "#2B7DE9") -> bytes:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def _make_win(tmp_path: Path, *, num_files: int = 3, with_screenshot: bool = True):
    lib = tmp_path / "lib"
    lib.mkdir()
    files: list[Path] = []
    for i in range(num_files):
        p = lib / f"cover_{i:02d}.png"
        _make_png(p, 200 + i * 20, 140 + i * 10, "#3366AA" if i % 2 == 0 else "#AA6633")
        files.append(p)
    relink_target = lib / "relocated_cover.png"
    _make_png(relink_target, 220, 150, "#33AA66")

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        ws_list_visible=True,
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    ws2 = store.create_workspace("Secondary", is_temp=True, activate=False)["id"]
    row_ids: list[str] = []
    for p in files:
        e = store.add_workspace_file(p, workspace_id=ws1)
        row_ids.append(e["workspace_id"])
    shot_row_id = ""
    if with_screenshot:
        png_bytes = _make_png(tmp_path / "shot.png", 260, 160, "#CC44AA")
        entry = store.add_workspace_screenshot(
            dp["media_dir"], png_bytes, width_px=260, height_px=160, source_kind="clipboard", workspace_id=ws1
        )
        shot_row_id = entry["workspace_id"]
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 860)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, ws1, ws2, files, relink_target, row_ids, shot_row_id


def _pump(ms: int) -> None:
    app = QApplication.instance()
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        if app is not None:
            app.processEvents()
        time.sleep(0.01)


def test_async_missing_offline_retry_locate_and_stale_gen_discard(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, files, relink_target, row_ids, shot_row_id = _make_win(tmp_path, num_files=3)
    try:
        ws = win.workspace
        ws._check_timeout_local_ms = 120
        ws._check_timeout_net_ms = 120
        ws._network_roots_cache = {"Z:\\"}

        # Track whether file 1 is "offline" (slow SMB hang) and file 0 is missing
        smb_online = {"ok": False}

        def fake_checker(path_str: str) -> bool:
            if Path(path_str) == files[0]:
                return False  # missing
            if Path(path_str) == files[1]:
                if not smb_online["ok"]:
                    time.sleep(0.35)  # exceed 120ms timeout -> Offline
                    return True
                return True
            return Path(path_str).exists()

        ws._exists_checker = fake_checker
        ws._item_health.clear()
        ws.refresh()
        _pump(260)

        c0 = ws._cards_by_row_id[row_ids[0]]
        c1 = ws._cards_by_row_id[row_ids[1]]
        c2 = ws._cards_by_row_id[row_ids[2]]
        assert c0.health_state() == "missing"
        assert c0.health_badge.text() == "Missing"
        assert c0.health_action_btn.text() == "Locate…"
        assert c1.health_state() == "offline"
        assert c1.health_badge.text() == "Offline"
        assert c1.health_action_btn.text() == "Retry"
        assert c2.health_state() == "ok"  # local healthy card never blocked!

        # Stale generation results are silently discarded
        cur_gen = ws._check_gen
        ws._on_check_finished(cur_gen - 1, row_ids[2], "missing", "stale")
        assert c2.health_state() == "ok"

        # Retry recovers file 1 once SMB comes back online
        smb_online["ok"] = True
        ws.retry_item_check(row_ids[1])
        _pump(180)
        assert ws._cards_by_row_id[row_ids[1]].health_state() == "ok"

        # Locate… relinks missing file 0 cleanly to relink_target
        with patch("app.ui.workspace_pane.QFileDialog.getOpenFileName", return_value=(str(relink_target), "")):
            ok = ws.locate_missing_file(row_ids[0], store.list_workspace_items(ws1)[0]["item_id"])
            assert ok is True
        _pump(150)
        assert ws._cards_by_row_id[row_ids[0]].health_state() == "ok"
        assert Path(store.list_workspace_items(ws1)[0]["record"]["resolved_path"]) == relink_target
        assert relink_target.exists()
        assert shot_row_id in ws._cards_by_row_id
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_three_pane_ctrl_f_routing_and_esc_restore(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _ws1, _ws2, _files, _relink, _row_ids, _shot = _make_win(tmp_path, num_files=3)
    try:
        # 1. Left EXPLORER focused -> tree inline filter
        win.nav_pane.tree.setFocus()
        app.processEvents()
        win._open_search()
        app.processEvents()
        assert win.nav_pane.is_filter_open()
        assert not win.workspace.is_filter_open()
        win.nav_pane.close_inline_filter()
        app.processEvents()

        # 2. Center Browser focused -> browser search bar
        win.explorer.grid.setFocus()
        app.processEvents()
        win._open_search()
        app.processEvents()
        assert win.explorer.search_edit.hasFocus()
        assert not win.workspace.is_filter_open()

        # 3. Workspace tray focused -> inline tray filter bar
        win.workspace.focus_tray()
        app.processEvents()
        win._open_search()
        app.processEvents()
        assert win.workspace.is_filter_open()
        assert win.workspace.ws_filter_edit.hasFocus()

        # Filtering matches substring and shows count / "No matches"
        win.workspace.ws_filter_edit.setText("cover_01")
        app.processEvents()
        assert len(win.workspace._selection_order) == 1
        assert win.workspace.ws_filter_count.text() == "1 / 4"

        win.workspace.ws_filter_edit.setText("nonexistent_xyz")
        app.processEvents()
        assert len(win.workspace._selection_order) == 0
        assert win.workspace.ws_filter_count.text() == "No matches"

        # Esc closes tray filter and restores tray focus
        win._on_escape()
        app.processEvents()
        assert not win.workspace.is_filter_open()
        assert len(win.workspace._selection_order) == 4
        assert win.workspace.tray_has_focus()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_header_actions_sort_add_copy_clear_batch_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, files, relink_target, row_ids, _shot = _make_win(tmp_path, num_files=3, with_screenshot=False)
    try:
        ws = win.workspace
        orig_order = list(ws._selection_order)
        # Apply manual reorder first
        ws.reorder_cards([orig_order[2]], 0, record_undo=False)
        manual_order = list(ws._selection_order)
        assert manual_order[0] == orig_order[2]

        # Display sort Name does NOT clobber DB manual order!
        ws.set_sort_mode("name")
        app.processEvents()
        assert ws._selection_order == orig_order
        ws.set_sort_mode("manual")
        app.processEvents()
        assert ws._selection_order == manual_order

        # + Add Files… adds reference only
        with patch("app.ui.workspace_pane.QFileDialog.getOpenFileNames", return_value=([str(relink_target)], "")):
            assert ws.add_files_dialog() == 1
        assert len(store.list_workspace_items(ws1)) == 4

        # Copy All Paths copies all 4 disk paths
        assert ws.copy_workspace_paths() == 4
        assert len([l for l in QApplication.clipboard().text().splitlines() if l.strip()]) == 4

        # Clear References… asks confirmation + supports batch Ctrl+Z undo + leaves disk untouched!
        orig_bytes = {p: p.read_bytes() for p in files + [relink_target]}
        with patch("app.ui.dialog_base.ask_confirm", return_value=False) as mock_no:
            assert ws.clear_references_with_batch_undo() is False
            assert mock_no.call_count == 1
            assert len(store.list_workspace_items(ws1)) == 4
        with patch("app.ui.dialog_base.ask_confirm", return_value=True):
            assert ws.clear_references_with_batch_undo() is True
        assert len(store.list_workspace_items(ws1)) == 0
        ws.undo_last_removal()
        app.processEvents()
        assert len(store.list_workspace_items(ws1)) == 4
        for p, b in orig_bytes.items():
            assert p.exists() and p.read_bytes() == b
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_context_menu_reference_only_zero_disk_delete_and_shutdown_inflight(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, ws2, files, _relink, row_ids, shot_row_id = _make_win(tmp_path, num_files=3)
    try:
        ws = win.workspace
        # Multi-select first two cards, right-click card 0 -> preserves multi-select!
        ws._selected_row_ids = {row_ids[0], row_ids[1]}
        ws._selection_anchor_id = row_ids[0]
        menu, h = ws._build_card_context_menu(row_ids[0], "file", store.list_workspace_items(ws1)[0]["item_id"])
        assert len(h["sel_ids"]) == 2
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        joined = " | ".join(texts)
        assert "Move to Workspace" in joined
        assert "Copy to Workspace" in joined
        assert "Set Status" in joined
        assert "Remove 2 References" in joined
        # ZERO disk delete options anywhere in WORKSPACES menu!
        for forbidden in ("Delete File", "Recycle Bin", "Delete Permanently", "Shift+Del"):
            assert forbidden not in joined, f"Forbidden disk-delete item found: {forbidden}"
        menu.deleteLater()

        # Missing card includes Locate…; Offline card includes Retry Check
        ws._cards_by_row_id[row_ids[0]].set_health_state("missing", "gone")
        m_miss, h_miss = ws._build_card_context_menu(row_ids[0], "file", store.list_workspace_items(ws1)[0]["item_id"])
        assert "locate" in h_miss
        m_miss.deleteLater()

        ws._cards_by_row_id[row_ids[1]].set_health_state("offline", "timeout")
        m_off, h_off = ws._build_card_context_menu(row_ids[1], "file", store.list_workspace_items(ws1)[1]["item_id"])
        assert "retry" in h_off
        m_off.deleteLater()

        # Clean shutdown while async checks are actively running
        def slow_checker(_p: str) -> bool:
            time.sleep(0.25)
            return True

        ws._exists_checker = slow_checker
        ws._item_health.clear()
        ws.refresh()
        ws.shutdown()
        assert ws._closing is True
        assert shot_row_id in ws._cards_by_row_id
        assert ws2 != ws1
    finally:
        win.close()
        app.processEvents()
        store.close()
