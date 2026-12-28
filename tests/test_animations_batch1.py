"""Tests for Batch 1 smooth animations: helper, settings, panels, More fields, cards, large folder."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.animations import (
    MAX_DURATION_MS,
    anim_duration,
    get_animation_mode,
    is_animating,
    set_animation_mode,
    stop_all_animations,
)
from app.ui.dialogs import SettingsBackupDialog
from app.ui.main_window import MainWindow


def test_animation_duration_clamp_and_modes() -> None:
    try:
        set_animation_mode("on")
        assert get_animation_mode() == "on"
        assert anim_duration(150) == 150
        assert anim_duration(900) == MAX_DURATION_MS == 250

        set_animation_mode("reduced")
        assert 40 <= anim_duration(160) <= 90
        assert anim_duration(160, allow_in_reduced=False) == 0

        set_animation_mode("off")
        assert anim_duration(150) == 0
        assert anim_duration(200) == 0
    finally:
        set_animation_mode("system")


def test_settings_dialog_persists_animation_mode(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(library_root=str(tmp_path), auto_backup_on_close=False)
    dlg = SettingsBackupDialog(cfg, data_paths, on_restore_callback=lambda _p: None)
    try:
        idx = dlg.anim_combo.findData("reduced")
        assert idx >= 0
        dlg.anim_combo.setCurrentIndex(idx)
        dlg._save_and_accept()
        assert cfg.animation_mode == "reduced"
    finally:
        dlg.close()
        app.processEvents()


def test_panels_more_fields_cards_and_large_folder_performance(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LARGE_LIB"
    lib.mkdir()
    files: list[Path] = []
    for i in range(320):
        p = lib / f"design_{i:03d}.cdr"
        p.write_bytes(b"synth")
        files.append(p)

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        animation_mode="on",
    )
    store = DataStore(data_paths["db_path"], lib)
    set_animation_mode("on")
    win = MainWindow(cfg, data_paths, store)
    win.resize(1360, 820)
    win.show()
    app.processEvents()
    try:
        # Large folder (320 files) loads cleanly with ZERO explorer per-item animations
        assert win.explorer.visible_count() == 320
        assert not is_animating(win.explorer)
        assert not is_animating(win.explorer.table)
        assert not is_animating(win.explorer.grid)

        # More fields animates and rapid re-toggle interrupts cleanly
        md = win.workspace_inspector.more_details
        md.set_expanded(True)
        assert md.is_expanded()
        assert is_animating(md.content, "height")
        md.set_expanded(False)
        assert not md.is_expanded()
        stop_all_animations()

        # Off mode runs instantaneously without active animations
        set_animation_mode("off")
        md.set_expanded(True)
        assert not is_animating(md.content, "height")
        assert md.content.maximumHeight() > 100000

        # Panel restore/hide & Workspace sidebar toggle work smoothly with interruption
        set_animation_mode("on")
        win._toggle_folders_panel(False)
        win._toggle_folders_panel(True)
        assert win.left_panel.isVisible()

        win.workspace.set_sidebar_visible(True)
        assert is_animating(win.workspace.ws_splitter, "splitter")
        win.workspace.set_sidebar_visible(False)
        assert not win.workspace.is_sidebar_expanded()
        stop_all_animations()

        # Single card add fades in; bulk >20 skips per-card opacity animations
        win.workspace.add_files([files[0]])
        app.processEvents()
        assert len(win.workspace._cards_by_row_id) == 1
        win.workspace.add_files(files[1:26])
        app.processEvents()
        assert len(win.workspace._cards_by_row_id) == 26
        assert all(not is_animating(c, "opacity") for c in win.workspace._cards_by_row_id.values())

        # Removing a card updates DB immediately even mid-animation & Undo works
        first_row = next(iter(win.workspace._cards_by_row_id.keys()))
        win.workspace._on_remove_clicked(first_row)
        assert len(store.list_workspace_items()) == 25
        assert win.workspace.undo_last_removal() is True
        assert len(store.list_workspace_items()) == 26
    finally:
        stop_all_animations()
        set_animation_mode("system")
        win.close()
        app.processEvents()
        store.close()
