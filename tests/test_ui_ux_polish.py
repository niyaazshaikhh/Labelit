"""Tests for approved UI/UX polish: collapsible panels, Ctrl+K, guide, undo, saved layout."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.command_palette import CommandPaletteDialog
from app.ui.guide_dialog import QuickGuideDialog
from app.ui.main_window import MainWindow


def test_collapsible_panels_command_palette_undo_and_layout_memory(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sample = lib / "cover.cdr"
    sample.write_bytes(b"synthetic")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)

    # Collapsible panels default to collapsed (beginner-friendly)
    assert not win.inspector.more_details.is_expanded()
    assert not win.search_pane.more_filters.is_expanded()

    # Toggle them open and verify Undo works on label edits
    win.inspector.more_details.set_expanded(True)
    win.search_pane.more_filters.set_expanded(True)
    win.inspector.show_selection([sample])
    win.inspector.client_edit.setText("First Brand")
    win.inspector.flush_save()
    win.inspector.client_edit.setText("Second Brand")
    win.inspector.flush_save()
    assert win.inspector.client_edit.text() == "Second Brand"
    assert win.inspector.undo_last_change() is True
    assert win.inspector.client_edit.text() == "First Brand"

    # Command palette searches cleanly
    cmds = win._build_commands()
    palette = CommandPaletteDialog(cmds, parent=win)
    palette.search_edit.setText("dark")
    assert palette.list_widget.count() == 1
    assert "Theme: Dark" in palette.list_widget.item(0).text()
    palette.close()

    # Quick guide dialog builds cleanly
    guide = QuickGuideDialog(parent=win)
    guide.close()

    # Closing saves layout, mid splitter sizes, & expanded states
    win.resize(1180, 720)
    win.center_stack.setCurrentIndex(2)
    win._on_escape()
    assert win.center_stack.currentIndex() == 0  # Esc returns to Files
    win.close()
    app.processEvents()

    reloaded = AppConfig.load(data_paths["root"])
    assert reloaded.more_details_expanded is True
    assert reloaded.more_filters_expanded is True
    assert reloaded.window_width == 1180
    assert reloaded.window_height == 720
    assert reloaded.splitter_sizes and len(reloaded.splitter_sizes) == 3
    assert reloaded.mid_splitter_sizes and len(reloaded.mid_splitter_sizes) == 2
