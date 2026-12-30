"""End-to-end cross-pane synchronization checks across Labelit views."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _write_png(path: Path, color: str = "#3B82F6") -> None:
    img = QImage(80, 60, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    img.save(str(path), "PNG")


def test_full_app_cross_pane_synchronization(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "Designs"
    sub = lib / "Packaging"
    sub.mkdir(parents=True)
    img = sub / "cover.png"
    _write_png(img)

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
    )
    store = DataStore(dp["db_path"], lib)
    win = MainWindow(cfg, dp, store)
    win.show()
    app.processEvents()
    try:
        # 1. Folder navigation syncs window title & Go menu immediately
        win.explorer.navigate_to(sub)
        app.processEvents()
        assert "Packaging" in win.windowTitle()
        win._update_go_menu_state()
        assert win.act_go_up.text() == "Up to Designs"

        # 2. Explorer view-mode switch syncs bottom status_view_btn & View menu
        win.explorer.set_view_mode("list")
        app.processEvents()
        assert "List" in win.status_view_btn.toolTip()
        win._update_view_menu_state()
        assert win.act_view_list.text().startswith("✓")

        win.explorer.set_view_mode("grid")
        app.processEvents()
        assert "Thumbnails" in win.status_view_btn.toolTip()

        # 3. Adding/removing file from Explorer syncs Workspace, status bar, and File export
        win._on_explorer_ws_add([img])
        app.processEvents()
        assert "Workspace 1: 1" in win.count_label.text()
        win._update_file_menu_state()
        assert win.act_export_refs.isEnabled() is True

        win._on_explorer_ws_remove([img])
        app.processEvents()
        assert "Workspace 1: 0" in win.count_label.text()
        win._update_file_menu_state()
        assert win.act_export_refs.isEnabled() is False

        # 4. Workflow canvas changes sync status_wf_btn, Inspector badge, title & tray card
        win._open_workflow_canvas()
        app.processEvents()
        assert win.top_toggle_left_btn.isEnabled() is False
        wc = win._workflow_canvas
        wf_id = wc._workflow_id
        store.add_workflow_node(wf_id, node_kind="step", step_kind="design", title="Concept", x=80, y=80)
        wc.workflow_changed.emit(wf_id)
        app.processEvents()
        assert win.status_wf_btn.isHidden() is False

        win.return_to_files()
        app.processEvents()
        assert win.top_toggle_left_btn.isEnabled() is True
        assert win.status_wf_btn.isHidden() is False
        assert win.workspace.workflow_card is not None
        assert win.workspace.workflow_card.isHidden() is False

        # 5. Image editor save emits labels_changed & restores title/panels on exit
        seen_labels: list[str] = []
        win.bus.labels_changed.connect(seen_labels.append)
        rec = store.get_or_register_file(img)
        win._open_image_editor("file", str(rec["id"]))
        app.processEvents()
        assert win.shot_editor.side_panel.isVisible() is True
        win.shot_editor.state_saved.emit("file", str(rec["id"]))
        app.processEvents()
        assert str(rec["id"]) in seen_labels
        win.return_to_files()
        app.processEvents()
        assert "Packaging" in win.windowTitle()
        assert win.top_toggle_right_btn.isEnabled() is True

        # 6. Theme switching updates chrome controls cleanly
        win._cycle_light_dark_theme()
        app.processEvents()
        assert "Dark Modern" in win.top_theme_btn.toolTip()
        win._cycle_light_dark_theme()
        app.processEvents()
        assert "Light" in win.top_theme_btn.toolTip()
    finally:
        win.close()
        app.processEvents()
