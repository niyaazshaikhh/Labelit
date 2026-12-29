"""Tests for Workflow Canvas Phase 5: step nodes, custom steps, file attach, approval branch, rework loops, sticky notes, undo."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workflow_nodes import STEP_SPECS, StepNodeItem, StickyNodeItem


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    img = QImage(80, 56, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def test_workflow_phase5_steps_sticky_rework_attach_undo(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = _make_png(lib / "front_cover.png", "#0078D4")
    f2 = lib / "die_layout.cdr"
    f2.write_bytes(b"synthetic-cdr-for-step-attach")
    hashes = {f1: _sha256(f1), f2: _sha256(f2)}

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Summer Covers")
    store.add_workspace_file(f1, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, paths, store)
    win.resize(1360, 780)
    win.show()
    app.processEvents()
    try:
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        wc = win._workflow_canvas
        assert wc is not None

        # 1. Create all built-in step kinds + custom step + sticky note
        n_des = wc.add_step_node("design", scene_pos=QPointF(-360.0, 0.0))
        n_dai = wc.add_step_node("dai", scene_pos=QPointF(-100.0, 0.0))
        n_pnc = wc.add_step_node("punch", scene_pos=QPointF(160.0, 0.0))
        n_app = wc.add_step_node("approval", scene_pos=QPointF(420.0, 0.0))
        n_sht = wc.add_step_node("sheet", scene_pos=QPointF(680.0, 0.0))
        n_cus = wc.add_step_node("custom", scene_pos=QPointF(-100.0, 150.0), title="Foil Stamp", color="#F472B6")
        n_stk = wc.add_sticky_note(scene_pos=QPointF(160.0, 160.0), note="Keep 2 mm foil margin.")
        app.processEvents()

        assert n_des is not None and n_des.color() == STEP_SPECS["design"][2]
        assert n_cus is not None and n_cus.title() == "Foil Stamp" and n_cus.color() == "#F472B6"
        assert isinstance(n_stk, StickyNodeItem)
        assert wc.node_count() == 7

        # 2. Rename step via right details panel & attach files (paths only!)
        wc._on_node_edit_requested(n_des.node_id)
        app.processEvents()
        assert wc.node_panel.isVisible()
        wc.np_title_edit.setText("Cover Design v2")
        QTest.qWait(450)
        app.processEvents()
        assert n_des.title() == "Cover Design v2"

        added = wc.attach_files_to_step(n_des.node_id, [f1, f2])
        assert added == 2
        assert len(n_des.attached_files()) == 2
        assert wc.np_files_list.count() == 2

        # Duplicate attach ignored
        assert wc.attach_files_to_step(n_des.node_id, [f1]) == 0

        # 3. Forward flow + Approval branching + TWO backward rework loops
        wc._on_connection_dropped(n_des.node_id, "out", n_dai.node_id, "in", "")
        wc._on_connection_dropped(n_dai.node_id, "out", n_pnc.node_id, "in", "")
        wc._on_connection_dropped(n_pnc.node_id, "out", n_app.node_id, "in", "")
        wc._on_connection_dropped(n_app.node_id, "out", n_sht.node_id, "in", "")
        # Backward rework arrows (Approval -> Design and Punch -> Design)
        wc._on_connection_dropped(n_app.node_id, "out", n_des.node_id, "in", "")
        wc._on_connection_dropped(n_pnc.node_id, "out", n_des.node_id, "in", "")
        app.processEvents()

        e_rw1 = next(e for e in wc._edges_by_id.values() if e.source_node_id == n_app.node_id and e.target_node_id == n_des.node_id)
        e_rw2 = next(e for e in wc._edges_by_id.values() if e.source_node_id == n_pnc.node_id and e.target_node_id == n_des.node_id)
        e_ok = next(e for e in wc._edges_by_id.values() if e.source_node_id == n_app.node_id and e.target_node_id == n_sht.node_id)
        assert e_rw1.is_rework
        assert e_rw2.is_rework
        assert not e_ok.is_rework
        # Rework loops must stack at distinct elevated heights above nodes (no overlap!)
        assert e_rw1._rework_top_y is not None and e_rw2._rework_top_y is not None
        assert abs(e_rw1._rework_top_y - e_rw2._rework_top_y) >= 30.0
        assert e_rw1._rework_top_y < n_des.pos().y() - 40.0

        # 4. Persistence across close & reopen
        wc.flush_save()
        wc.done_btn.click()
        app.processEvents()
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        assert wc.node_count() == 7
        assert wc.edge_count() == 6
        reloaded_des = wc._nodes_by_id[n_des.node_id]
        assert isinstance(reloaded_des, StepNodeItem)
        assert reloaded_des.title() == "Cover Design v2"
        assert len(reloaded_des.attached_files()) == 2
        assert isinstance(wc._nodes_by_id[n_stk.node_id], StickyNodeItem)

        # 5. Delete custom step + undo restores it
        cus_item = wc._nodes_by_id[n_cus.node_id]
        wc.scene.clearSelection()
        cus_item.setSelected(True)
        wc.delete_selected_nodes()
        app.processEvents()
        assert wc.node_count() == 6
        wc.undo()
        app.processEvents()
        assert wc.node_count() == 7
        assert wc._nodes_by_id[n_cus.node_id].title() == "Foil Stamp"

        # 6. Deleting sticky note + undo restores remarks
        stk_item = wc._nodes_by_id[n_stk.node_id]
        wc.scene.clearSelection()
        stk_item.setSelected(True)
        wc.delete_selected_nodes()
        wc.undo()
        app.processEvents()
        assert wc._nodes_by_id[n_stk.node_id].note() == "Keep 2 mm foil margin."

        # 7. Deleting a step with attached files + edges and undoing restores everything
        wc.scene.clearSelection()
        reloaded_des.setSelected(True)
        wc.delete_selected_nodes()
        assert wc.edge_count() == 3
        wc.undo()
        app.processEvents()
        assert wc.edge_count() == 6
        assert len(wc._nodes_by_id[n_des.node_id].attached_files()) == 2

        # 8. Original files completely untouched
        for p, h in hashes.items():
            assert _sha256(p) == h
    finally:
        win.close()
        app.processEvents()
