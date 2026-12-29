"""Tests for multi-workspace migration, CRUD, delete+undo, scoping, and wrapping layout."""

from __future__ import annotations

import io
import os
import sqlite3
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.prompt_export import save_workspace_prompt_bundle
from app.ui.main_window import MainWindow


def _png_bytes(color=(40, 130, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 50), color).save(buf, format="PNG")
    return buf.getvalue()


def test_legacy_single_workspace_migration_is_lossless(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "legacy_cover.cdr"
    f1.write_bytes(b"legacy-bytes")
    data_paths = ensure_data_layout(tmp_path / "appdata")

    # Build a legacy database WITHOUT `workspaces` table or `workspace_id` column
    conn = sqlite3.connect(str(data_paths["db_path"]))
    conn.executescript(
        """
        CREATE TABLE files (
            id TEXT PRIMARY KEY,
            path_kind TEXT NOT NULL,
            rel_path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            ext TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime_ns INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT,
            cdr_format TEXT,
            status TEXT NOT NULL DEFAULT 'unlabeled',
            missing INTEGER NOT NULL DEFAULT 0,
            last_seen_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE file_labels (
            file_id TEXT PRIMARY KEY,
            client_brand TEXT NOT NULL DEFAULT '',
            product TEXT NOT NULL DEFAULT '',
            design_type TEXT NOT NULL DEFAULT '',
            production_type TEXT NOT NULL DEFAULT '',
            approval_status TEXT NOT NULL DEFAULT '',
            style_tags_raw TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            custom_fields_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE workspace_screenshots (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            source_kind TEXT NOT NULL DEFAULT 'clipboard',
            image_relpath TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            width_px INTEGER NOT NULL DEFAULT 0,
            height_px INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE workspace_items (
            id TEXT PRIMARY KEY,
            item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')),
            item_id TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            added_at TEXT NOT NULL,
            UNIQUE (item_type, item_id)
        );
        INSERT INTO files(id, path_kind, rel_path, name, ext, size_bytes, mtime_ns, status, missing, last_seen_at, created_at, updated_at)
        VALUES ('file-1', 'library_relative', 'legacy_cover.cdr', 'legacy_cover.cdr', '.cdr', 12, 0, 'done', 0, '2026-01-01', '2026-01-01', '2026-01-01');
        INSERT INTO file_labels(file_id, client_brand, note, updated_at)
        VALUES ('file-1', 'Apex', 'Keep foil margin', '2026-01-01');
        INSERT INTO workspace_screenshots(id, title, source_kind, image_relpath, sha256, width_px, height_px, note, created_at, updated_at)
        VALUES ('shot-1', 'Old Shot', 'clipboard', 'workspace/shot-1.png', 'abc', 80, 50, 'Old note', '2026-01-01', '2026-01-01');
        INSERT INTO workspace_items(id, item_type, item_id, sort_order, added_at)
        VALUES ('wi-1', 'file', 'file-1', 0, '2026-01-01');
        INSERT INTO workspace_items(id, item_type, item_id, sort_order, added_at)
        VALUES ('wi-2', 'screenshot', 'shot-1', 1, '2026-01-02');
        """
    )
    conn.commit()
    conn.close()

    # Open with new DataStore -> migrates cleanly into first workspace
    store = DataStore(data_paths["db_path"], lib)
    wss = store.list_workspaces()
    assert len(wss) == 1
    assert wss[0]["name"] == "Workspace 1"
    items = store.list_workspace_items(wss[0]["id"])
    assert len(items) == 2
    assert [i["name"] for i in items] == ["legacy_cover.cdr", "Old Shot"]
    assert store.get_file_record("file-1")["note"] == "Keep foil margin"
    store.close()


def test_workspace_scoping_at_autocomplete_export_duplicate_and_delete_undo(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    fa = lib / "brand_a_cover.cdr"
    fb = lib / "brand_b_banner.cdr"
    fa.write_bytes(b"a-bytes")
    fb.write_bytes(b"b-bytes")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], lib)

    ws1 = store.list_workspaces()[0]
    ws1 = store.rename_workspace(ws1["id"], "Alpha Job")
    rec_a = store.add_workspace_file(fa, workspace_id=ws1["id"])
    store.save_file_labels(rec_a["item_id"], status="done", client_brand="Alpha", note="Alpha note")

    ws2 = store.create_workspace("Beta Temp", is_temp=True, activate=True)
    rec_b = store.add_workspace_file(fb, workspace_id=ws2["id"])
    store.save_file_labels(rec_b["item_id"], status="in_progress", client_brand="Beta", note="Beta note")
    store.add_workspace_screenshot(
        data_paths["media_dir"], _png_bytes(), title="Beta Shot", note="Close crop", workspace_id=ws2["id"]
    )

    # @ autocomplete uses ONLY the active workspace (Beta Temp)
    cands_b = store.search_reference_candidates("")
    assert {c["name"] for c in cands_b} == {"brand_b_banner.cdr", "Beta Shot"}

    # Switching back to Alpha Job scopes @ autocomplete to Alpha only
    store.set_active_workspace(ws1["id"])
    cands_a = store.search_reference_candidates("")
    assert {c["name"] for c in cands_a} == {"brand_a_cover.cdr"}

    # Save Prompt names the output folder after the current workspace & includes only its items
    out_dir = tmp_path / "output"
    fixed_dt = datetime(2026, 12, 28, 16, 30, 0)
    bundle_b = save_workspace_prompt_bundle(
        store, data_paths["media_dir"], out_dir, workspace_id=ws2["id"], now_dt=fixed_dt
    )
    assert "Beta-Temp" in bundle_b.name
    md_b = (bundle_b / "prompt.md").read_text(encoding="utf-8")
    assert "Beta Temp" in md_b
    assert "brand_b_banner.cdr" in md_b
    assert "brand_a_cover.cdr" not in md_b

    # Duplicate workspace copies item links cleanly
    dup = store.duplicate_workspace(ws2["id"], activate=True)
    assert dup["item_count"] == 2
    assert dup["is_temp"] == 1

    # Delete workspace NEVER deletes real files or saved file labels, and Undo restores it
    snap = store.delete_workspace(ws2["id"])
    assert fb.is_file()
    assert store.get_file_record(rec_b["item_id"])["note"] == "Beta note"
    assert store.get_workspace(ws2["id"]) is None

    restored = store.restore_workspace_snapshot(snap)
    assert restored["name"] == "Beta Temp"
    assert restored["item_count"] == 2
    assert {i["name"] for i in store.list_workspace_items(restored["id"])} == {
        "brand_b_banner.cdr",
        "Beta Shot",
    }
    store.close()


def test_workspace_ui_sidebar_vertical_scroll_menu_and_undo(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    files = []
    for i in range(6):
        p = lib / f"design_{i}.cdr"
        p.write_bytes(f"data-{i}".encode())
        files.append(p)

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()

    # Horizontal scrollbar strictly off; vertical scrollbar AsNeeded; no draw_placeholder
    assert win.workspace.cards_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert win.workspace.cards_scroll.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    assert not hasattr(win.workspace, "draw_placeholder")

    # Add 6 files -> cards wrap into rows inside FlowLayout
    win.workspace.add_files(files)
    app.processEvents()
    assert win.workspace.cards_layout.count() == 7  # 6 cards + drop slot
    assert win.workspace.cards_layout.heightForWidth(420) > win.workspace.cards_layout.heightForWidth(900)

    # Sidebar defaults to collapsed initials strip and persists when toggled
    assert not win.workspace.is_sidebar_visible()
    win.workspace.set_sidebar_visible(True)
    app.processEvents()
    assert win.workspace.is_sidebar_visible()
    win.workspace.set_sidebar_visible(False)
    app.processEvents()
    assert not win.workspace.is_sidebar_visible()
    win.workspace.set_sidebar_visible(True)
    app.processEvents()
    assert win.workspace.is_sidebar_visible()

    # File > Workspace submenu holds all workspace actions
    ws_actions = [a.text() for a in win.menu_workspace.actions() if a.text()]
    for expected in (
        "New Workspace…",
        "New Temporary Workspace",
        "Rename Workspace…",
        "Duplicate Workspace",
        "Add Selected Files",
        "Paste Files or Screenshot",
        "Clear Workspace…",
        "Delete Workspace…",
        "Undo Remove / Delete",
        "Expand Workspace List",
    ):
        assert expected in ws_actions

    # Annotate menu hidden on main screen, visible only while editor is open
    assert not win.menu_annotate.menuAction().isVisible()

    # Explorer-style top bar exposes Back, Forward, Up, and Refresh (replacing old hidden-button rule)
    assert hasattr(win.explorer, "back_btn")
    assert hasattr(win.explorer, "fwd_btn")
    assert hasattr(win.explorer, "up_btn")
    assert hasattr(win.explorer, "refresh_btn")
    assert not hasattr(win, "home_btn")

    # Workspace sidebar has only ONE "+" button, and no Paste/Add/Clear buttons on workspace bar
    assert not hasattr(win.workspace, "sb_hide_btn")
    assert not hasattr(win.workspace, "sb_rename_btn")
    assert not hasattr(win.workspace, "sb_dup_btn")
    assert not hasattr(win.workspace, "sb_del_btn")
    assert not hasattr(win.workspace, "paste_btn")
    assert not hasattr(win.workspace, "add_sel_btn")
    assert not hasattr(win.workspace, "clear_btn")

    # Right panel Open buttons are compact icon-only
    assert win.inspector.open_corel_btn.text() == ""
    assert win.inspector.open_default_btn.text() == ""

    # Drop hint card hidden once workspace has items
    assert not win.workspace.drop_slot.isVisible()

    # Tooltip policy: ~1s delay + always show tooltips even on disabled widgets
    from PySide6.QtWidgets import QPushButton, QStyle
    assert app.style().styleHint(QStyle.StyleHint.SH_ToolTip_WakeUpDelay) == 1000
    assert win.workspace_inspector.save_prompt_btn.testAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)

    # Workspace card Remove button is icon-only (no "Remove" text) and undoable
    rem_btns = win.workspace.findChildren(QPushButton, "cardRemoveBtn")
    assert rem_btns and all(b.text() == "" and not b.icon().isNull() and b.toolTip() for b in rem_btns)
    first_count = len(store.list_workspace_items())
    rem_btns[0].click()
    app.processEvents()
    assert len(store.list_workspace_items()) == first_count - 1
    assert win.workspace.undo_banner.isVisible()
    assert win.workspace._banner_timer.isActive()
    assert 6500 <= win.workspace._banner_timer.interval() <= 14000
    assert win.workspace.undo_banner.y() == win.workspace.toggle_list_btn.y() or abs(
        win.workspace.undo_banner.geometry().center().y() - win.workspace.header_label.geometry().center().y()
    ) <= 6
    assert win.workspace.undo_banner.geometry().left() >= win.workspace.count_pill.geometry().right()
    assert win.workspace.undo_last_removal() is True
    app.processEvents()
    assert len(store.list_workspace_items()) == first_count
    # Next undo step on the stack is the earlier add_files batch; undoing it hides the banner
    assert win.workspace.undo_banner.isVisible()
    assert win.workspace._banner_timer.isActive()
    assert 6500 <= win.workspace._banner_timer.interval() <= 14000
    assert win.workspace.undo_banner.y() == win.workspace.toggle_list_btn.y() or abs(
        win.workspace.undo_banner.geometry().center().y() - win.workspace.header_label.geometry().center().y()
    ) <= 6
    assert win.workspace.undo_banner.geometry().left() >= win.workspace.count_pill.geometry().right()
    assert win.workspace.undo_last_removal() is True
    app.processEvents()
    assert len(store.list_workspace_items()) == 0
    assert not win.workspace.undo_banner.isVisible()

    # Delete workspace with confirmation -> Undo banner & menu action restore everything
    ws_temp = win.workspace.create_temporary_workspace()
    win.workspace.add_files(files[:2])
    app.processEvents()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    assert win.workspace.delete_workspace_with_confirm(ws_temp["id"]) is True
    app.processEvents()
    assert win.workspace.undo_banner.isVisible()
    assert win.workspace._banner_timer.isActive()
    assert 6500 <= win.workspace._banner_timer.interval() <= 14000
    assert win.workspace.undo_banner.y() == win.workspace.toggle_list_btn.y() or abs(
        win.workspace.undo_banner.geometry().center().y() - win.workspace.header_label.geometry().center().y()
    ) <= 6
    assert win.workspace.undo_banner.geometry().left() >= win.workspace.count_pill.geometry().right()
    assert win.workspace.can_undo_delete()
    win._update_file_menu_state()
    assert win.act_ws_undo_delete.isEnabled()
    assert all(f.is_file() for f in files[:2])

    restored = win.workspace.undo_delete_workspace()
    app.processEvents()
    assert restored is not None and restored["name"] == ws_temp["name"]
    assert len(store.list_workspace_items(restored["id"])) == 2
    assert not win.workspace.undo_banner.isVisible()

    # Right Labels panel remains healthy
    assert win.right_panel.isVisible()
    assert win.right_panel.width() >= 300

    # Save & reopen preserves active workspace and sidebar state
    active_before = win.workspace.active_workspace_id()
    win.close()
    app.processEvents()
    reloaded_cfg = AppConfig.load(data_paths["root"])
    assert reloaded_cfg.active_workspace_id == active_before
    assert reloaded_cfg.ws_list_visible is True


def test_workspace_initials_and_collapsed_strip_drop(tmp_path: Path) -> None:
    from PySide6.QtCore import QMimeData, QPointF, QUrl
    from PySide6.QtGui import QDropEvent

    from app.ui.workspace_pane import _WsInitialsTile, compute_workspace_initials

    # Pure initials + collision disambiguation
    initials = compute_workspace_initials(
        [
            {"id": "1", "name": "Workspace 1"},
            {"id": "2", "name": "Temp"},
            {"id": "3", "name": "Summer Highlights"},
        ]
    )
    assert initials == {"1": "W1", "2": "T", "3": "SH"}

    colliding = compute_workspace_initials(
        [
            {"id": "a", "name": "Temp"},
            {"id": "b", "name": "Test"},
            {"id": "c", "name": "Temp 1"},
        ]
    )
    assert colliding["c"] == "T1"
    assert len(set(colliding.values())) == 3
    assert colliding["a"].startswith("T") and colliding["b"].startswith("T")

    # Collapsed strip never hides, switches on click, and accepts drop onto specific target workspace
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    dropped = lib / "drop_to_temp.cdr"
    dropped.write_bytes(b"drop-bytes")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws_active = store.list_workspaces()[0]
    ws_temp = store.create_workspace("Temp", is_temp=True, activate=False)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()

    # Expanded shows + and ... menu button only
    assert hasattr(win.workspace, "sb_new_btn") and hasattr(win.workspace, "sb_more_btn")
    _menu, acts = win.workspace._build_workspace_menu(ws_active["id"])
    assert set(("temp", "rename", "duplicate", "delete")).issubset(acts.keys())

    # Collapse -> narrow strip, STILL visible, initials tiles rendered (wait for <=250ms anim)
    win.workspace.set_sidebar_visible(False)
    import time as _tc

    _cdeadline = _tc.perf_counter() + 0.45
    while win.workspace.ws_sidebar.width() > 52 and _tc.perf_counter() < _cdeadline:
        app.processEvents()
        _tc.sleep(0.01)
    assert win.workspace.ws_sidebar.isVisible()
    assert win.workspace.ws_sidebar.width() <= 52
    assert win.workspace.ws_stack.currentIndex() == 1

    tiles = win.workspace.strip_holder.findChildren(_WsInitialsTile)
    assert len(tiles) == 2
    temp_tile = next(t for t in tiles if t.ws_id == ws_temp["id"])
    assert "Temp" in temp_tile.toolTip()

    # Drop file directly onto NON-ACTIVE Temp tile (full DragEnter -> DragMove -> Drop)
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(dropped))])
    pt = QPointF(10, 10)
    enter = QDragEnterEvent(pt.toPoint(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    move = QDragMoveEvent(pt.toPoint(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop = QDropEvent(pt, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    app.sendEvent(temp_tile, enter)
    app.sendEvent(temp_tile, move)
    app.sendEvent(temp_tile, drop)
    app.processEvents()
    assert enter.isAccepted() and move.isAccepted() and drop.isAccepted()
    assert len(store.list_workspace_items(ws_active["id"])) == 0
    assert [i["name"] for i in store.list_workspace_items(ws_temp["id"])] == ["drop_to_temp.cdr"]

    # Clicking collapsed tile switches active workspace
    win.workspace.switch_workspace(ws_temp["id"])
    app.processEvents()
    assert win.workspace.active_workspace_id() == ws_temp["id"]

    # Re-expand cleanly (wait for smooth <= 250ms animation to finish if active)
    win.workspace.set_sidebar_visible(True)
    import time as _t

    _deadline = _t.perf_counter() + 1.5
    while win.workspace.ws_sidebar.width() < 200 and _t.perf_counter() < _deadline:
        app.processEvents()
        _t.sleep(0.01)
    assert win.workspace.ws_stack.currentIndex() == 0
    assert win.workspace.ws_sidebar.width() >= 200
    win.close()
    app.processEvents()
