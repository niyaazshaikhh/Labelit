"""Inspector Phase 3 tests: rich @link autocomplete, fuzzy filter, Esc isolation, broken-link warnings, jump routing & char counter."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_png(path: Path, color: str = "#2266AA") -> bytes:
    img = QImage(64, 48, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def _make_env(tmp_path: Path):
    lib = tmp_path / "library"
    (lib / "A").mkdir(parents=True)
    (lib / "B").mkdir(parents=True)
    f_ws = lib / "A" / "front_cover.png"
    f_missing = lib / "A" / "gone_cover.png"
    f_recent = lib / "B" / "archive_sticker.png"
    _make_png(f_ws, "#2266AA")
    _make_png(f_missing, "#AA6622")
    _make_png(f_recent, "#22AA66")
    shot_bytes = _make_png(tmp_path / "shot.png", "#CC44AA")

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    ws2 = store.create_workspace("Dai Queue", is_temp=True, activate=False)["id"]
    r_ws = store.add_workspace_file(f_ws, workspace_id=ws1)
    r_miss = store.add_workspace_file(f_missing, workspace_id=ws1)
    r_recent = store.get_or_register_file(f_recent)
    r_shot = store.add_workspace_screenshot(
        dp["media_dir"], shot_bytes, width_px=64, height_px=48, title="Collar Capture", workspace_id=ws1
    )
    win = MainWindow(cfg, dp, store)
    win.resize(1360, 820)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, ws1, ws2, r_ws, r_miss, r_recent, r_shot, f_missing


def test_at_link_btn_sources_categories_fuzzy_keyboard_and_clamping(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _ws1, ws2, r_ws, _r_miss, r_recent, _r_shot, _f_miss = _make_env(tmp_path)
    try:
        wi = win.workspace_inspector
        ne = wi.note_edit
        ne.setFocus()
        ne.insertPlainText("Check")
        app.processEvents()

        # Click at_link_btn -> auto-inserts leading space before '@' and opens popup
        wi.at_link_btn.click()
        app.processEvents()
        assert ne.toPlainText() == "Check @"
        popup = ne._popup
        assert popup.isVisible()

        cats = {(popup.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("category") for i in range(popup.count())}
        assert "In Workspace" in cats
        assert "Capture" in cats
        assert "Workspace" in cats
        assert "File" in cats

        # Popup clamps cleanly inside top-level window on right edge
        win_tl = win.mapToGlobal(QPoint(0, 0))
        win_br = win.mapToGlobal(QPoint(win.width(), win.height()))
        pg = popup.frameGeometry()
        assert pg.left() >= win_tl.x()
        assert pg.right() <= win_br.x()
        assert pg.bottom() <= win_br.y()

        # Active workspace items prioritized before other workspaces and recent files
        first_cat = (popup.item(0).data(Qt.ItemDataRole.UserRole) or {}).get("category")
        assert first_cat in ("In Workspace", "Capture")

        # Fuzzy filter ("frcv" matches "front_cover.png") + Down/Up + Tab accept
        QTest.keyClicks(ne, "frcv")
        app.processEvents()
        assert popup.isVisible()
        assert popup.count() >= 1
        assert "front_cover.png" in popup.item(0).text()
        QTest.keyClick(ne, Qt.Key.Key_Tab)
        app.processEvents()
        assert not popup.isVisible()
        assert "@front_cover.png" in ne.toPlainText()
        assert r_ws["item_id"] in ne.get_canonical_note()
        assert ne.hasFocus()

        # Normal Enter (popup closed) inserts newline cleanly
        before_lines = ne.toPlainText().count("\n")
        QTest.keyClick(ne, Qt.Key.Key_Return)
        app.processEvents()
        assert ne.toPlainText().count("\n") == before_lines + 1

        # Cross-workspace link insertion (ws:<id>)
        QTest.keyClicks(ne, "@Dai")
        app.processEvents()
        assert popup.isVisible()
        dai_row = next(
            i for i in range(popup.count())
            if (popup.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("id") == f"ws:{ws2}"
        )
        popup.setCurrentRow(dai_row)
        QTest.keyClick(ne, Qt.Key.Key_Return)
        app.processEvents()
        assert f"[[ref:ws:{ws2}|" in ne.get_canonical_note()
        assert r_recent["id"] not in ne.get_canonical_note()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_esc_closes_popup_only_without_clearing_selections(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _ws1, _ws2, _r_ws, _r_miss, _r_recent, _r_shot, _f_miss = _make_env(tmp_path)
    try:
        # Select a card in tray so we verify Esc inside popup does NOT clear it
        order = list(win.workspace._selection_order)
        win.workspace._selected_row_ids = {order[0]}
        win.workspace._sync_card_selection_visuals()

        ne = win.workspace_inspector.note_edit
        ne.setFocus()
        app.sendEvent(ne, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_At, Qt.KeyboardModifier.ShiftModifier, "@"))
        app.processEvents()
        assert ne._popup.isVisible()

        QTest.keyClick(ne, Qt.Key.Key_Escape)
        app.processEvents()
        assert not ne._popup.isVisible()
        assert ne.hasFocus()
        assert win.workspace.selected_row_ids() == [order[0]]
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_broken_links_jump_routing_char_counter_and_lifecycle(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, ws2, r_ws, r_miss, _r_recent, _r_shot, f_missing = _make_env(tmp_path)
    try:
        wi = win.workspace_inspector
        ne = wi.note_edit
        # Remove missing file from disk before rendering note
        f_missing.unlink()

        canonical = (
            f"See {format_ref_token(r_ws['item_id'], 'front_cover.png')} and "
            f"{format_ref_token(r_miss['item_id'], 'gone_cover.png')} and "
            f"{format_ref_token('00000000-0000-0000-0000-000000000099', 'deleted_item')} and "
            f"{format_ref_token(f'ws:{ws2}', 'Dai Queue')}"
        )
        ne.set_canonical_note(canonical)
        wi._update_note_char_count()
        app.processEvents()

        # Broken targets styled with warning reason cached & HoverPreviewCard populates cleanly
        assert r_miss["item_id"] in ne._broken_links
        assert "Missing on disk" in ne._broken_links[r_miss["item_id"]]
        assert "00000000-0000-0000-0000-000000000099" in ne._broken_links
        assert f"ws:{ws2}" not in ne._broken_links
        assert ne._hover_card.populate(store, win.thumbnails, f"ws:{ws2}") is True
        assert "Dai Queue" in ne._hover_card.title_label.text()
        assert ne._hover_card.populate(store, win.thumbnails, r_miss["item_id"]) is True
        assert "Missing on disk" in ne._hover_card.meta_label.text()

        # Character counter updates live
        assert wi.note_char_count.isVisible()
        assert int(wi.note_char_count.text()) == len(ne.toPlainText())

        # Jump routing: broken link shows non-crashing toast; ws:<id> switches workspace
        win._jump_to_reference(r_miss["item_id"])
        app.processEvents()
        assert "Missing on disk" in (win.status_msg_label.text() + " " + win.status_msg_label.toolTip())
        win._jump_to_reference(f"ws:{ws2}")
        app.processEvents()
        assert win.workspace.active_workspace_id() == ws2

        # Popups close cleanly on workspace switch
        assert not ne._popup.isVisible()
        assert not ne._hover_card.isVisible()
        assert ws1 != ws2
    finally:
        win.close()
        app.processEvents()
        store.close()
