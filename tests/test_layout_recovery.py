"""Regression tests for right Labels panel visibility, zero-width guard, and View > Reset Layout."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 200), (35, 65, 110)).save(buf, format="PNG")
    return buf.getvalue()


def test_labels_panel_survives_zero_config_editor_toggle_and_reset(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")

    # Simulate corrupted config.json where right Labels panel was saved at width 0
    bad_cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        splitter_sizes=[225, 1195, 0],
        mid_splitter_sizes=[730, 0],
    )
    bad_cfg.save(data_paths["root"])

    loaded = AppConfig.load(data_paths["root"])
    store = DataStore(data_paths["db_path"], lib)
    ws_shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Test Shot")

    win = MainWindow(loaded, data_paths, store)
    win.resize(1400, 860)
    win.show()
    app.processEvents()

    # Sanitizer recovers healthy widths immediately on launch
    assert win.right_panel.isVisible()
    assert win.right_panel.width() >= 300
    assert win.workspace_inspector.save_prompt_btn.isVisible()
    assert not win.splitter.isCollapsible(2)

    # Attempting to force splitter right panel to 0 must NOT collapse it
    win.splitter.setSizes([225, 1175, 0])
    app.processEvents()
    assert win.right_panel.width() >= 300

    # Opening screenshot editor switches to full-screen editor (hides main panels),
    # and closing it restores the exact previous window size & panel layout!
    prev_size = (win.width(), win.height())
    prev_splitter = win.splitter.sizes()
    win._open_image_editor("screenshot", ws_shot["item_id"])
    app.processEvents()
    assert not win.left_panel.isVisible()
    assert not win.workspace.isVisible()
    assert not win.right_panel.isVisible()
    assert win.shot_editor.side_panel.isVisible()
    assert win.menu_annotate.menuAction().isVisible()
    assert win.shot_editor.item_title_edit.text() == "Test Shot"

    # Collapse & re-expand editor's own side panel
    win.shot_editor.set_side_panel_visible(False)
    app.processEvents()
    assert not win.shot_editor.side_panel.isVisible()
    win.shot_editor.set_side_panel_visible(True)
    app.processEvents()
    assert win.shot_editor.side_panel.isVisible()

    # Edit title & note inside editor -> flushed on close -> visible back in Inspector
    win.shot_editor.item_title_edit.setText("Renamed Shot")
    win.shot_editor.item_note_edit.setPlainText("Edited in full-screen")
    win.shot_editor.close_editor()
    app.processEvents()
    assert win.left_panel.isVisible()
    assert win.workspace.isVisible()
    assert win.right_panel.isVisible()
    assert win.right_panel.width() >= 300
    assert (win.width(), win.height()) == prev_size
    assert win.splitter.sizes() == prev_splitter
    assert not win.menu_annotate.menuAction().isVisible()
    assert win.inspector.shot_title_edit.text() == "Renamed Shot"
    assert "Edited in full-screen" in win.inspector.shot_note_edit.toPlainText()

    # Hide via View menu and bring back
    win.act_toggle_labels.setChecked(False)
    app.processEvents()
    assert not win.right_panel.isVisible()
    win.act_toggle_labels.setChecked(True)
    app.processEvents()
    assert win.right_panel.isVisible()
    assert win.right_panel.width() >= 300

    # Reset Layout works cleanly
    win.act_toggle_folders.setChecked(False)
    win.act_toggle_labels.setChecked(False)
    win.reset_layout()
    app.processEvents()
    assert win.left_panel.isVisible()
    assert win.workspace.isVisible()
    assert win.right_panel.isVisible()
    assert win.right_panel.width() >= 300

    # Save & reopen: healthy splitter sizes persisted
    win.close()
    app.processEvents()
    reloaded = AppConfig.load(data_paths["root"])
    assert reloaded.splitter_sizes is not None and reloaded.splitter_sizes[2] >= 300
