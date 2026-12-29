"""Tests for Workflow Canvas Phase 1: entry icon, shell, pan/zoom/Fit, autosave, Done/Esc/Home."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    sample = lib / "sample_cover.cdr"
    sample.write_bytes(b"synthetic-cdr-content-for-workflow-test")
    sample_hash = _sha256(sample)

    data_paths = ensure_data_layout(tmp_path / "data")
    db_path = data_paths["db_path"]
    store = DataStore(db_path, lib)
    ws1 = store.list_workspaces()[0]
    store.rename_workspace(ws1["id"], "Summer Covers")
    store.add_workspace_file(sample, workspace_id=ws1["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws1["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    return win, store, ws1, sample, sample_hash


def test_workflow_canvas_phase1_lifecycle_and_autosave(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, store, ws1, sample, sample_hash = _make_window(tmp_path)
    try:
        # 1. Entry icon button sits beside workspace name with tooltip and non-null icon
        btn = win.workspace_inspector.workflow_btn
        assert btn is not None
        assert not btn.icon().isNull()
        assert "Workflow Canvas" in btn.toolTip()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # Lazy-loaded: not constructed until opened
        assert win._workflow_canvas is None

        # 2. Open via button click
        btn.click()
        app.processEvents()
        assert win.is_workflow_active()
        assert win.center_stack.currentIndex() == 5
        assert win.windowTitle() == "Labelit - Workflow: Summer Covers"
        assert win.left_panel.isHidden()
        assert win.workspace.isHidden()
        assert win.right_panel.isHidden()
        assert win.left_restore_strip.isHidden()
        assert win.ws_restore_strip.isHidden()
        assert win.right_restore_strip.isHidden()
        assert not win.menu_annotate.menuAction().isVisible()
        assert win.menuBar().isVisible()
        assert win.home_layout_action.isVisible()

        wc = win._workflow_canvas
        assert wc is not None
        assert wc.done_btn.text() == "Done"
        assert wc.empty_card.isVisible()

        # 3. Pan & zoom & verify debounced autosave persists to SQLite
        wc.zoom_in()
        wc.zoom_in()
        z_after = wc.view.zoom_level()
        assert z_after > 1.3
        wc.view.centerOn(QPointF(240.0, -120.0))
        wc.view._emit_viewport_changed()
        QTest.qWait(450)
        app.processEvents()

        saved_wf = store.get_or_create_default_workflow(ws1["id"])
        assert abs(saved_wf["viewport"]["zoom"] - z_after) < 0.02
        assert abs(saved_wf["viewport"]["cx"] - 240.0) < 5.0
        assert abs(saved_wf["viewport"]["cy"] - (-120.0)) < 5.0

        # 4. Done button closes canvas and restores all 3 panels + title bar
        wc.done_btn.click()
        app.processEvents()
        assert not win.is_workflow_active()
        assert win.center_stack.currentIndex() == 0
        assert not win.left_panel.isHidden()
        assert not win.workspace.isHidden()
        assert not win.right_panel.isHidden()
        assert win.windowTitle() == "Labelit - Summer Covers"

        # 5. Reopening restores saved viewport exactly
        btn.click()
        app.processEvents()
        assert abs(wc.view.zoom_level() - z_after) < 0.02

        # 6. Fit resets empty canvas smoothly to 100% centered on origin
        wc.fit_to_view()
        wc.flush_save()
        app.processEvents()
        assert abs(wc.view.zoom_level() - 1.0) < 0.01

        # 7. Esc closes canvas and restores panels
        win._on_escape()
        app.processEvents()
        assert not win.is_workflow_active()
        assert win.center_stack.currentIndex() == 0
        assert not win.left_panel.isHidden()
        assert not win.right_panel.isHidden()

        # 8. Separate workspace has its own workflow & saved viewport
        ws2 = store.create_workspace("Winter Posters", is_temp=False, activate=True)
        win.workspace.switch_workspace(ws2["id"])
        app.processEvents()
        btn.click()
        app.processEvents()
        assert win.windowTitle() == "Labelit - Workflow: Winter Posters"
        wc.zoom_out()
        z_ws2 = wc.view.zoom_level()
        assert z_ws2 < 0.9
        wc.flush_save()

        # Home layout action works cleanly from Workflow Canvas
        win.home_layout_action.trigger()
        app.processEvents()
        assert not win.is_workflow_active()
        assert win.center_stack.currentIndex() == 0
        assert not win.left_panel.isHidden()
        assert not win.workspace.isHidden()
        assert not win.right_panel.isHidden()
        assert win.windowTitle() == "Labelit - Winter Posters"

        # Verify ws2 viewport stayed separate from ws1
        assert abs(store.get_or_create_default_workflow(ws2["id"])["viewport"]["zoom"] - z_ws2) < 0.02
        assert abs(store.get_or_create_default_workflow(ws1["id"])["viewport"]["zoom"] - 1.0) < 0.02

        # 9. Deleting a workspace and undoing preserves its workflow record
        snap = store.delete_workspace(ws2["id"])
        assert store.conn.execute(
            "SELECT COUNT(*) FROM workflows WHERE workspace_id = ?", (ws2["id"],)
        ).fetchone()[0] == 0
        store.restore_workspace_snapshot(snap)
        restored_wf = store.get_or_create_default_workflow(ws2["id"])
        assert abs(restored_wf["viewport"]["zoom"] - z_ws2) < 0.02

        # 10. Original file byte-for-byte unchanged
        assert _sha256(sample) == sample_hash
    finally:
        win.close()
        app.processEvents()
