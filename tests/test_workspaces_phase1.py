"""Tests for Workspaces Phase 1 Visual Integrity, Card Polish, Rail Toggle & Clarity."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors
from app.ui.workspace_pane import compute_workspace_initials


def _png_bytes(w: int = 300, h: int = 120) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (220, 230, 240)).save(buf, format="PNG")
    return buf.getvalue()


def _make_win(tmp_path: Path, lib: Path, *, sidebar_visible: bool = True):
    app = QApplication.instance() or QApplication([])
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode="grid",
        ws_list_visible=sidebar_visible,
        first_run_guide_shown=True,
    )
    store = DataStore(dp["db_path"], lib)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 780)
    win.show()
    app.processEvents()
    win.explorer.wait_for_load(2500)
    return app, win, store


def test_ws_theme_tokens_present_in_dark_and_light() -> None:
    required = (
        "ws_rail_bg",
        "ws_rail_item_hover",
        "ws_rail_item_active",
        "ws_toggle_bg",
        "ws_toggle_hover",
        "ws_toggle_active_bg",
        "ws_toggle_border",
        "ws_card_bg",
        "ws_card_hover",
        "ws_card_sel",
        "ws_card_sel_border",
        "ws_thumb_bg",
        "ws_thumb_border",
        "ws_remove_bg",
        "ws_remove_hover_bg",
        "ws_empty_hint_fg",
        "ws_drop_border",
    )
    for mode in ("dark", "light"):
        cols = theme_colors(mode)
        for key in required:
            assert key in cols and cols[key], f"Missing {key} in {mode}"


def test_card_polish_badges_soft_remove_toggle_and_collapsed_rail(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    cdr = lib / "B-ZONE 2 COLOUR (N-T).cdr"
    cdr.write_bytes(b"synth")

    app, win, store = _make_win(tmp_path, lib, sidebar_visible=True)
    try:
        ws = win.workspace
        ws_id = ws.active_workspace_id()
        store.add_workspace_file(cdr, workspace_id=ws_id)
        store.add_workspace_screenshot(win.data_paths["media_dir"], _png_bytes(), title="Screenshot 11", workspace_id=ws_id)
        ws.refresh()
        app.processEvents()

        # 1) Neutral toggle styling & dynamic tooltip
        assert ws.toggle_list_btn.objectName() == "wsToggleBtn"
        assert ws.toggle_list_btn.toolTip() == "Collapse Workspaces rail"

        # 2) Card framing, 2-line label box, softened X opacity & tooltips
        assert len(ws._cards_by_row_id) == 2
        file_card = ws._cards_by_path[str(cdr)]
        shot_card = next(c for c in ws._cards_by_row_id.values() if c.item_type == "screenshot")

        assert file_card.height() == shot_card.height()
        assert file_card.name_lbl.wordWrap() is True
        assert file_card.name_lbl.height() >= 26
        assert "original file stays on disk" in file_card.rem_btn.toolTip().lower()
        assert abs(file_card._rem_opacity.opacity() - 0.30) < 0.02

        # Direct hover brightens X to 1.0, leaving restores muted opacity
        file_card.eventFilter(file_card.rem_btn, QEvent(QEvent.Type.Enter))
        assert abs(file_card._rem_opacity.opacity() - 1.0) < 0.02
        file_card.eventFilter(file_card.rem_btn, QEvent(QEvent.Type.Leave))
        assert file_card._rem_opacity.opacity() < 0.90

        # Clarified badge tooltips (W5)
        assert file_card.st_dot.toolTip().startswith("Status:")
        assert str(lib) in file_card.kind_icon.toolTip()
        assert "unlinked" in shot_card.kind_icon.toolTip().lower()

        # 3) Bottom padding clearance (W3)
        assert ws.cards_holder.contentsMargins().bottom() >= 8
        assert ws.strip_layout.contentsMargins().bottom() >= 4

        # 4) Collapsed rail keeps '+' and '...' accessible + smart monogram tooltips (W1)
        ws2 = store.create_workspace("Temp", is_temp=True)
        ws3 = store.create_workspace("Test", is_temp=False)
        initials = compute_workspace_initials(store.list_workspaces())
        assert initials[ws2["id"]] != initials[ws3["id"]]

        ws.set_sidebar_visible(False)
        ws.refresh()
        app.processEvents()
        assert ws.toggle_list_btn.toolTip() == "Expand Workspaces rail"
        assert ws.ws_stack.currentIndex() == 1
        assert ws.strip_new_btn.isVisible() is True
        assert ws.strip_more_btn.isVisible() is True

        # Check tile tooltip format "<Name> · <N> item(s)"
        tips = []
        for i in range(ws.strip_layout.count()):
            w = ws.strip_layout.itemAt(i).widget()
            if w is not None:
                tips.append(w.toolTip())
        assert any("Workspace 1" in t and "2 items" in t for t in tips), tips
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_empty_workspace_non_destructive_hint(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    app, win, store = _make_win(tmp_path, lib, sidebar_visible=True)
    try:
        ws = win.workspace
        assert ws.drop_slot.isVisible() is True
        text_labels = [lbl.text() for lbl in ws.drop_slot.findChildren(type(ws.header_label))]
        combined = " ".join(text_labels).lower()
        assert "drop files here" in combined
        assert "never moved or deleted" in ws.drop_slot.toolTip().lower()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_workspace_tray_workflow_button_opens_and_syncs_canvas(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    app, win, store = _make_win(tmp_path, lib, sidebar_visible=True)
    try:
        ws = win.workspace
        assert ws.workflow_btn.isVisible() is True
        assert "workflow" in ws.workflow_btn.toolTip().lower()
        assert ws.workflow_btn.isChecked() is False

        ws.workflow_btn.click()
        app.processEvents()
        assert win.is_workflow_active() is True
        assert ws.workflow_btn.isChecked() is True
        assert win.workspace_inspector.workflow_btn.isChecked() is True

        win.return_to_files()
        app.processEvents()
        assert win.is_workflow_active() is False
        assert ws.workflow_btn.isChecked() is False
        assert win.workspace_inspector.workflow_btn.isChecked() is False
    finally:
        win.close()
        app.processEvents()
        store.close()
