"""Workspaces Phase 4 tests: tray drop zone, card reorder, cross-workspace transfer & outbound drag."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workspace_pane import (
    LABELIT_PATHS_MIME,
    _WS_CARD_REORDER_MIME,
    _WS_REORDER_MIME,
    _WsInitialsTile,
    _card_drag_badge_label,
    _make_ws_drag_badge_pixmap,
    decode_card_reorder_mime,
    encode_card_reorder_mime,
)


def _make_png(path: Path, w: int = 240, h: int = 160, color: str = "#2B7DE9") -> bytes:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def _make_win(tmp_path: Path, *, num_files: int = 4, with_screenshot: bool = False):
    lib = tmp_path / "lib"
    lib.mkdir()
    files: list[Path] = []
    for i in range(num_files):
        p = lib / f"design_{i:02d}.png"
        _make_png(p, 200 + i * 16, 140 + i * 8, "#3366AA" if i % 2 == 0 else "#AA6633")
        files.append(p)
    extra = lib / "extra_drop.png"
    _make_png(extra, 180, 120, "#44AA66")
    extra2 = lib / "extra_drop_2.png"
    _make_png(extra2, 180, 120, "#CC8833")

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
    ws2 = store.create_workspace("Temp Target", is_temp=True, activate=False)["id"]
    for p in files:
        store.add_workspace_file(p, workspace_id=ws1)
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
    return win, store, ws1, ws2, files, [extra, extra2], shot_row_id


def _file_mime(paths: list[Path]) -> QMimeData:
    m = QMimeData()
    m.setData(LABELIT_PATHS_MIME, "\n".join(str(p) for p in paths).encode("utf-8"))
    m.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    return m


def _card_mime(src_ws_id: str, row_ids: list[str]) -> QMimeData:
    m = QMimeData()
    m.setData(_WS_CARD_REORDER_MIME, encode_card_reorder_mime(src_ws_id, row_ids))
    return m


def test_tray_drop_banner_duplicate_skip_and_badge_sync(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, files, extras, _shot = _make_win(tmp_path, num_files=2)
    try:
        ws = win.workspace
        toasts: list[str] = []
        ws.status_message.connect(toasts.append)
        orig_bytes = {p: p.read_bytes() for p in files + extras}

        # Drag external files over tray -> banner & accent border appear
        mime = _file_mime([files[0], extras[0], extras[1]])
        enter_ev = QDragEnterEvent(
            QPoint(40, 40), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        ws.eventFilter(ws.cards_holder, enter_ev)
        app.processEvents()
        assert enter_ev.isAccepted()
        assert ws._tray_drop_active is True
        assert ws._drop_banner.isVisible()
        assert "Add reference to" in ws._drop_banner.text()
        assert "originals untouched" in ws._drop_banner.text()

        # Drag leave clears overlay cleanly
        ws.eventFilter(ws.cards_scroll.viewport(), QDragLeaveEvent())
        app.processEvents()
        assert ws._tray_drop_active is False
        assert not ws._drop_banner.isVisible()

        # Re-enter and drop 2 new + 1 duplicate -> summary toast + badge & status sync
        ws.eventFilter(ws.cards_holder, enter_ev)
        drop_ev = QDropEvent(
            QPointF(40, 40),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        ws.eventFilter(ws.cards_holder, drop_ev)
        app.processEvents()
        assert not ws._drop_banner.isVisible()
        assert len(store.list_workspace_items(ws1)) == 4
        assert any("Added 2 · 1 already in" in t for t in toasts), f"Got toasts: {toasts}"
        assert ": 4" in win.count_label.text()
        members = {Path(x) for x in win._explorer_ws_member_paths()}
        assert extras[0] in members and extras[1] in members

        # Dropping already-present single file -> concise duplicate toast
        toasts.clear()
        added = ws.add_files([files[0]])
        assert added == 0
        assert any("Already in" in t for t in toasts), f"Got toasts: {toasts}"

        # Originals untouched on disk
        for p, b in orig_bytes.items():
            assert p.exists() and p.read_bytes() == b
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_card_drag_reorder_persistence_undo_and_button_guard(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, _files, _extras, _shot = _make_win(tmp_path, num_files=4)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        assert len(order) == 4

        # rem_btn and kind_icon mouse press MUST NOT arm card drag
        c0 = ws._cards_by_row_id[order[0]]
        QTest.mousePress(c0.kind_icon, Qt.MouseButton.LeftButton)
        assert c0._drag_start_pos is None
        QTest.mousePress(c0.rem_btn, Qt.MouseButton.LeftButton)
        assert c0._drag_start_pos is None

        # Insertion index math + crisp 2px insertion line during dragMove
        c2 = ws._cards_by_row_id[order[2]]
        mime = _card_mime(ws1, [order[0]])
        assert mime.hasFormat(_WS_CARD_REORDER_MIME)
        assert not mime.hasFormat(_WS_REORDER_MIME)
        assert not mime.hasFormat(LABELIT_PATHS_MIME)

        move_pt = QPoint(c2.geometry().right() - 4, c2.geometry().center().y())
        mv_ev = QDragMoveEvent(
            move_pt, Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        ws.eventFilter(ws.cards_holder, mv_ev)
        app.processEvents()
        assert mv_ev.isAccepted()
        assert ws._insert_line.isVisible()
        assert ws._insert_line.width() == 2
        idx = ws.compute_card_insert_index(move_pt)
        assert idx == 3

        # Drop card 0 after card 2 -> [order[1], order[2], order[0], order[3]]
        drop_ev = QDropEvent(
            QPointF(move_pt),
            Qt.DropAction.MoveAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        ws.eventFilter(ws.cards_holder, drop_ev)
        app.processEvents()
        assert not ws._insert_line.isVisible()
        expected = [order[1], order[2], order[0], order[3]]
        assert ws._selection_order == expected

        # Survives full refresh from SQLite
        ws.refresh()
        app.processEvents()
        assert ws._selection_order == expected

        # Ctrl+Z undo restores exact original order
        ws.undo_last_removal()
        app.processEvents()
        assert ws._selection_order == order

        # Multi-select reorder moves 2 cards together preserving relative order
        assert ws.reorder_cards([order[0], order[1]], 4)
        assert ws._selection_order == [order[2], order[3], order[0], order[1]]
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_cross_workspace_move_copy_screenshot_expanded_and_collapsed_with_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, ws2, files, _extras, shot_row_id = _make_win(tmp_path, num_files=3, with_screenshot=True)
    try:
        ws = win.workspace
        orig_bytes = {p: p.read_bytes() for p in files}
        items_ws1 = store.list_workspace_items(ws1)
        file0_row = next(it["workspace_id"] for it in items_ws1 if it["item_type"] == "file")
        file0_item_id = next(it["item_id"] for it in items_ws1 if it["workspace_id"] == file0_row)
        # Pre-seed duplicate of file0 in ws2 so we verify undo does NOT remove pre-existing items
        pre_dup = store.add_workspace_item_ref("file", file0_item_id, workspace_id=ws2)
        assert not pre_dup["already_present"]

        # Expanded rail row hover cues: Move (plain) vs Copy (Ctrl), same-ws no-op
        ws_list = ws.ws_list
        row_ws1 = next(r for r in range(ws_list.count()) if ws_list.item(r).data(Qt.ItemDataRole.UserRole) == ws1)
        row_ws2 = next(r for r in range(ws_list.count()) if ws_list.item(r).data(Qt.ItemDataRole.UserRole) == ws2)
        pt_ws1 = ws_list.visualItemRect(ws_list.item(row_ws1)).center()
        pt_ws2 = ws_list.visualItemRect(ws_list.item(row_ws2)).center()

        # Drag unlinked screenshot onto SAME workspace row -> ignored (no-op)
        shot_mime = _card_mime(ws1, [shot_row_id])
        same_ev = QDragMoveEvent(
            pt_ws1, Qt.DropAction.MoveAction, shot_mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        ws_list.dragMoveEvent(same_ev)
        assert not same_ev.isAccepted()

        # Drag onto OTHER workspace row without Ctrl -> "Move reference"
        mv_ev = QDragMoveEvent(
            pt_ws2, Qt.DropAction.MoveAction, shot_mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        ws_list.dragMoveEvent(mv_ev)
        assert mv_ev.isAccepted()
        assert ws_list._drop_action_text == "Move reference"

        # Drop moves unlinked screenshot reference from ws1 -> ws2
        drop_mv = QDropEvent(
            QPointF(pt_ws2),
            Qt.DropAction.MoveAction,
            shot_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        ws_list.dropEvent(drop_mv)
        app.processEvents()
        assert ws_list._drop_target_row == -1
        assert all(it["workspace_id"] != shot_row_id for it in store.list_workspace_items(ws1))
        assert any(it["item_type"] == "screenshot" for it in store.list_workspace_items(ws2))

        # Undo restores screenshot to ws1 and removes it from ws2
        ws.undo_last_removal()
        app.processEvents()
        assert any(it["workspace_id"] == shot_row_id for it in store.list_workspace_items(ws1))
        assert all(it["item_type"] != "screenshot" for it in store.list_workspace_items(ws2))

        # Ctrl+Drop on collapsed _WsInitialsTile copies file0 + screenshot (keeping source!)
        ws.set_sidebar_visible(False)
        app.processEvents()
        tiles = {t.ws_id: t for t in ws.strip_holder.findChildren(_WsInitialsTile)}
        assert ws1 in tiles and ws2 in tiles
        t1, t2 = tiles[ws1], tiles[ws2]
        base_tip = t2.toolTip()

        combo_mime = _card_mime(ws1, [file0_row, shot_row_id])
        # Same-workspace tile -> ignored
        same_t = QDragMoveEvent(
            QPoint(10, 10), Qt.DropAction.CopyAction, combo_mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier
        )
        t1.dragMoveEvent(same_t)
        assert not same_t.isAccepted()

        # Other-workspace tile with Ctrl -> "Copy reference" cue
        cp_t = QDragMoveEvent(
            QPoint(10, 10), Qt.DropAction.CopyAction, combo_mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier
        )
        t2.dragMoveEvent(cp_t)
        assert cp_t.isAccepted()
        assert t2.drop_cue() == "Copy reference"

        # Leave restores base tooltip & clears cue
        t2.dragLeaveEvent(QDragLeaveEvent())
        assert t2.drop_cue() == ""
        assert t2.toolTip() == base_tip

        # Ctrl+Drop copies screenshot (new) and skips duplicate file0
        drop_cp = QDropEvent(
            QPointF(10, 10),
            Qt.DropAction.CopyAction,
            combo_mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        t2.dropEvent(drop_cp)
        app.processEvents()
        assert len(store.list_workspace_items(ws1)) == 4  # source untouched
        assert len(store.list_workspace_items(ws2)) == 2  # pre_dup + screenshot

        # Undo copy removes ONLY newly added screenshot — keeps pre_dup!
        ws.undo_last_removal()
        app.processEvents()
        ws2_after = store.list_workspace_items(ws2)
        assert len(ws2_after) == 1
        assert ws2_after[0]["workspace_id"] == pre_dup["workspace_id"]

        # Real disk files untouched throughout
        for p, b in orig_bytes.items():
            assert p.exists() and p.read_bytes() == b
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_outbound_multiselect_drag_payload_and_badge_pixmap(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, files, _extras, shot_row_id = _make_win(tmp_path, num_files=2, with_screenshot=True)
    try:
        ws = win.workspace
        order = list(ws._selection_order)
        assert len(order) == 3 and shot_row_id in order

        # Select all 3 (2 disk files + 1 unlinked screenshot)
        ws.select_all_cards()
        mime, badge_lbl = ws.build_card_drag_mime(order[0])
        assert mime is not None
        assert badge_lbl == "3 items"

        decoded = decode_card_reorder_mime(mime)
        assert decoded == (ws1, order)

        # QUrl list & LABELIT_PATHS_MIME include ONLY the 2 real disk files (exclude unlinked screenshot!)
        urls = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        assert len(urls) == 2
        assert set(urls) == set(files)
        raw_paths = [Path(s) for s in bytes(mime.data(LABELIT_PATHS_MIME)).decode("utf-8").splitlines() if s.strip()]
        assert set(raw_paths) == set(files)

        # Truncation & badge pixmap rendering
        long_lbl = _card_drag_badge_label("very_long_artwork_filename_sample.cdr", 1)
        assert long_lbl.endswith("…") and len(long_lbl) <= 20
        pm = _make_ws_drag_badge_pixmap(badge_lbl)
        assert not pm.isNull() and pm.width() >= 68 and pm.height() == 26
    finally:
        win.close()
        app.processEvents()
        store.close()
