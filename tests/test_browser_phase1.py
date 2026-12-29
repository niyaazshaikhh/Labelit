"""Tests for Phase 1 center Address/Breadcrumb Toolbar + File/Folder Browser Grid."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.explorer_pane import _ROLE_STATUS
from app.ui.main_window import MainWindow


def test_uniform_card_geometry_labels_and_bottom_clearance(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    folder = lib / "Mockups"
    folder.mkdir(parents=True)
    # Create diverse item types: folder, white-bg PNG, SVG, generic/unknown extension
    img_path = lib / "white_cover.png"
    Image.new("RGB", (600, 400), (255, 255, 255)).save(img_path)
    svg_path = lib / "01-portfolio-cover.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="120"><rect width="200" height="120" fill="#0078D4"/></svg>',
        encoding="utf-8",
    )
    misc_path = lib / "notes.xyzapp"
    misc_path.write_bytes(b"synth")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode="grid",
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    store.add_workspace_file(svg_path)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1380, 760)
    win.show()
    app.processEvents()
    try:
        exp = win.explorer
        assert exp.view_mode == "grid"
        assert exp.grid.count() == 4

        # Every item shares identical card/thumb/label heights and non-empty label rects
        delegate = exp.grid_delegate
        sample_cell = QRect(0, 0, delegate.card_metrics()["cell_w"], delegate.card_metrics()["cell_h"])
        card_r, thumb_r, label_r = delegate.card_rects(sample_cell)
        assert label_r.height() >= 34
        assert label_r.top() > thumb_r.bottom()
        assert label_r.bottom() <= card_r.bottom()
        assert exp.grid.uniformItemSizes() is False

        # In-workspace item uses status dot metadata + clear "In <workspace>" tooltip
        ws_item = exp._grid_by_path[str(svg_path)]
        assert ws_item.data(_ROLE_STATUS) == "in_progress"
        assert "In Workspace" in ws_item.toolTip()

        # Bottom clearance wrapper keeps last row labels clear above Workspace splitter
        assert exp.grid_wrap.layout().contentsMargins().bottom() >= 8

        # Sort button exposes dynamic tooltip + direction cue
        assert "Sort: Name (Ascending)" == exp.sort_btn.toolTip()
        assert exp.sort_btn.property("sortDirection") == "asc"
        exp.sort_combo.setCurrentIndex(1)  # Name ↓
        app.processEvents()
        assert "Sort: Name (Descending)" == exp.sort_btn.toolTip()
        assert exp.sort_btn.property("sortDirection") == "desc"

        # Word wrap helper cleanly produces 1-2 lines without empty output
        fm = exp.fontMetrics()
        lines = delegate._wrap_elided_two_lines(fm, "01-portfolio-very-long-cover-artwork.svg", 120)
        assert 1 <= len(lines) <= 2
        assert all(line.strip() for line in lines)
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_breadcrumb_drive_label_and_nav_button_disabled_states(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder="C:\\",
        view_mode="grid",
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1600, 760)
    win.show()
    app.processEvents()
    try:
        exp = win.explorer
        # Root breadcrumb normalizes bare C: -> Local Disk (C:) (matching Explorer sidebar)
        if os.name == "nt":
            assert exp._crumb_parts and "Local Disk (C:)" in exp._crumb_parts[0][0], exp._crumb_parts
            exp._render_breadcrumbs_fit()
            app.processEvents()
            crumb_texts = []
            for i in range(exp.crumb_buttons_layout.count()):
                w = exp.crumb_buttons_layout.itemAt(i).widget()
                if w is not None and hasattr(w, "text"):
                    crumb_texts.append(w.text())
            assert any("Local Disk (C:)" in t for t in crumb_texts), crumb_texts

        # At root with no history, Back/Forward/Up are disabled with clear tooltips
        assert exp.back_btn.isEnabled() is False
        assert exp.fwd_btn.isEnabled() is False
        assert exp.up_btn.isEnabled() is False
        assert "No previous" in exp.back_btn.toolTip()
        assert "No next" in exp.fwd_btn.toolTip()
        assert "root" in exp.up_btn.toolTip().lower()

        # Navigating deeper enables Back & Up
        exp.navigate_to(lib)
        app.processEvents()
        assert exp.up_btn.isEnabled() is True
    finally:
        win.close()
        app.processEvents()
        store.close()
