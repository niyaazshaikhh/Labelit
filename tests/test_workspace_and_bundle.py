"""Tests for VS Code Dark Modern defaults, persistent Workspace, @ order, and folder Save Prompt."""

from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.services.prompt_export import save_workspace_prompt_bundle
from app.ui.main_window import MainWindow
from app.ui.theme import build_stylesheet, theme_colors


def _png_bytes(color=(30, 120, 210)) -> bytes:
    img = Image.new("RGB", (80, 50), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_dark_modern_defaults_and_colours() -> None:
    cfg = AppConfig()
    assert cfg.theme == "dark_modern"
    assert cfg.trackpad_swipe_nav is True

    c = theme_colors("dark")
    assert c["bg"].upper() == "#1F1F1F"
    assert c["side"].upper() == "#181818"
    assert c["border"].upper() == "#2B2B2B"
    assert c["text"].upper() == "#CCCCCC"
    assert c["primary"].upper() == "#0078D4"
    assert c["sel_bg"].upper() == "#04395E"
    css = build_stylesheet("dark")
    assert "#1F1F1F" in css and "#0078D4" in css and "#04395E" in css


def test_workspace_persistence_at_ordering_and_bundle_export(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f_ws = lib / "ws_front.cdr"
    f_other = lib / "other_archive.cdr"
    f_ws.write_bytes(b"front-bytes")
    f_other.write_bytes(b"other-bytes")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], lib)
    r_other = store.get_or_register_file(f_other)
    store.save_file_labels(r_other["id"], status="done", note="Archive note")

    ws_file = store.add_workspace_file(f_ws)
    ws_shot = store.add_workspace_screenshot(
        data_paths["media_dir"], _png_bytes(), title="Foil Close-up", note="Check corners.", width_px=80, height_px=50
    )
    note_with_shot_ref = f"Compare with {format_ref_token(ws_shot['item_id'], 'Foil Close-up')}."
    store.save_file_labels(
        ws_file["item_id"], status="done", client_brand="Demo Brand", note=note_with_shot_ref
    )

    # @ search must return ONLY items currently in Workspace (files & screenshots)
    cands = store.search_reference_candidates("")
    assert len(cands) == 2
    assert all(c["in_workspace"] is True for c in cands)
    assert {c["id"] for c in cands} == {ws_file["item_id"], ws_shot["item_id"]}
    # Existing references to non-workspace files must still resolve cleanly by UUID
    assert store.get_note_name_lookup([r_other["id"]])[r_other["id"]] == "other_archive.cdr"

    # Close and reopen DB -> Workspace MUST persist
    store.close()
    reopened = DataStore(data_paths["db_path"], lib)
    items = reopened.list_workspace_items()
    assert len(items) == 2

    # Save Prompt folder bundle -> prompt.md + images/, NO .cdr copied, NO overwrite
    out_dir = tmp_path / "output"
    fixed_dt = datetime(2026, 12, 28, 15, 25, 0)
    b1 = save_workspace_prompt_bundle(
        reopened, data_paths["media_dir"], out_dir, bundle_name="demo", now_dt=fixed_dt
    )
    b2 = save_workspace_prompt_bundle(
        reopened, data_paths["media_dir"], out_dir, bundle_name="demo", now_dt=fixed_dt
    )
    assert b1 != b2
    assert (b1 / "prompt.md").is_file()
    imgs = list((b1 / "images").glob("*.png"))
    assert len(imgs) == 1
    assert list(b1.rglob("*.cdr")) == []

    md = (b1 / "prompt.md").read_text(encoding="utf-8")
    assert str(f_ws) in md
    assert "![Foil Close-up clean](images/" in md
    assert "Check corners." in md
    assert "[[ref:" not in md
    assert "**Product:**" not in md  # empty field skipped

    # Removing workspace item MUST NOT delete real file on disk
    reopened.remove_workspace_item(ws_file["workspace_id"])
    assert f_ws.is_file()
    assert len(reopened.list_workspace_items()) == 1
    reopened.close()


def test_trackpad_swipe_guarded_while_horizontally_scrollable(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    sub = lib / "Sub"
    sub.mkdir(parents=True)
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        trackpad_swipe_nav=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    win.explorer.navigate_to(sub)
    # Normal short text box inside right panel MUST allow swipe navigation
    win.inspector.client_edit.setText("Short")
    assert win._nav_filter._can_scroll_horizontally(win.inspector.client_edit) is False
    # Overflowing single-line input MUST block swipe so it scrolls sideways instead
    win.inspector.client_edit.setText("X" * 200)
    assert win._nav_filter._can_scroll_horizontally(win.inspector.client_edit) is True

    win.close()
    app.processEvents()


def test_workspace_accepts_drops_on_all_child_surfaces_and_explorer_urls(tmp_path: Path) -> None:
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent

    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "drop_list.cdr"
    f2 = lib / "drop_explorer.cdr"
    f3 = lib / "drop_placeholder.png"
    for f in (f1, f2, f3):
        f.write_bytes(b"synthetic")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    def send_drop(widget, mime: QMimeData) -> None:
        pos = QPointF(20, 20)
        enter = QDragEnterEvent(pos.toPoint(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(widget, enter)
        assert enter.isAccepted(), f"DragEnter rejected on {widget}"
        move = QDragMoveEvent(pos.toPoint(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(widget, move)
        assert move.isAccepted(), f"DragMove rejected on {widget}"
        drop = QDropEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(widget, drop)
        assert drop.isAccepted(), f"Drop rejected on {widget}"

    # 1. Drop onto drop_slot while workspace is empty (drop_slot is visible when empty)
    assert not hasattr(win.workspace, "draw_placeholder")
    assert not win.workspace.drop_slot.isHidden()
    m3 = QMimeData()
    m3.setUrls([QUrl.fromLocalFile(str(f3))])
    send_drop(win.workspace.drop_slot, m3)
    # Once non-empty, drop hint card hides automatically
    assert win.workspace.drop_slot.isHidden()

    # 2. Internal drag mime onto cards_scroll.viewport()
    m1 = QMimeData()
    m1.setData("application/x-labelit-paths", str(f1).encode("utf-8"))
    send_drop(win.workspace.cards_scroll.viewport(), m1)

    # 3. Windows Explorer URL drop onto cards_holder
    m2 = QMimeData()
    m2.setUrls([QUrl.fromLocalFile(str(f2))])
    send_drop(win.workspace.cards_holder, m2)

    names = {item["name"] for item in store.list_workspace_items()}
    assert names == {"drop_list.cdr", "drop_explorer.cdr", "drop_placeholder.png"}
    win.close()
    app.processEvents()
