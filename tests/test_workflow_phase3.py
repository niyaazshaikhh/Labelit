"""Tests for Workflow Canvas Phase 3: directional connections, branch/join, reconnect, delete, undo."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    img = QImage(80, 56, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def test_workflow_phase3_connections_branch_join_reconnect_undo(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    fa = _make_png(lib / "a_design.png", "#0078D4")
    fb = _make_png(lib / "b_dai.png", "#E2934A")
    fc = _make_png(lib / "c_punch.png", "#B180D7")
    fd = _make_png(lib / "d_sheet.png", "#73C991")
    hashes = {p: _sha256(p) for p in (fa, fb, fc, fd)}

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Summer Covers")
    for p in (fa, fb, fc, fd):
        store.add_workspace_file(p, workspace_id=ws["id"])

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

        # Place 4 nodes in a diamond layout
        wc.add_files([fa], scene_pos=QPointF(-240.0, 0.0))
        wc.add_files([fb], scene_pos=QPointF(40.0, -90.0))
        wc.add_files([fc], scene_pos=QPointF(40.0, 90.0))
        wc.add_files([fd], scene_pos=QPointF(320.0, 0.0))
        app.processEvents()
        by_path = {Path(n.file_path()): n for n in wc._nodes_by_id.values()}
        na, nb, nc, nd = by_path[fa], by_path[fb], by_path[fc], by_path[fd]

        # 1. Branch (A -> B, A -> C) and join (B -> D, C -> D)
        wc._on_connection_dropped(na.node_id, "out", nb.node_id, "in", "")
        wc._on_connection_dropped(na.node_id, "out", nc.node_id, "in", "")
        wc._on_connection_dropped(nb.node_id, "out", nd.node_id, "in", "")
        # Reverse drag (in <- out) also works!
        wc._on_connection_dropped(nd.node_id, "in", nc.node_id, "out", "")
        app.processEvents()
        assert wc.edge_count() == 4

        # Self-loop & duplicate rejected cleanly
        ed_self, ok_self = store.add_workflow_edge(wc.workflow_id(), na.node_id, na.node_id)
        assert not ok_self and ed_self is None
        wc._on_connection_dropped(na.node_id, "out", nb.node_id, "in", "")
        assert wc.edge_count() == 4

        # 2. Moving a node makes connected edges follow immediately
        edge_ab = next(
            e for e in wc._edges_by_id.values()
            if e.source_node_id == na.node_id and e.target_node_id == nb.node_id
        )
        old_p2 = edge_ab._p2
        nb.setPos(nb.pos() + QPointF(35.0, -25.0))
        app.processEvents()
        assert abs(edge_ab._p2.x() - (old_p2.x() + 35.0)) < 0.5
        assert abs(edge_ab._p2.y() - (old_p2.y() - 25.0)) < 0.5

        # 3. Reconnect A -> C to A -> D (Wait: let's add a temp target? Remove C->D first so no dup)
        edge_cd = next(
            e for e in wc._edges_by_id.values()
            if e.source_node_id == nc.node_id and e.target_node_id == nd.node_id
        )
        edge_ac = next(
            e for e in wc._edges_by_id.values()
            if e.source_node_id == na.node_id and e.target_node_id == nc.node_id
        )
        wc._on_connection_dropped(na.node_id, "out", nd.node_id, "in", edge_ac.edge_id)
        assert edge_ac.target_node_id == nd.node_id
        assert store.list_workflow_edges(wc.workflow_id())

        # Undo reconnect -> back to A -> C
        assert win.is_workflow_active()
        win._undo_last_edit()
        assert edge_ac.target_node_id == nc.node_id

        # 4. Delete selected edge & undo restores it
        wc.scene.clearSelection()
        edge_cd.setSelected(True)
        win._on_delete_action()
        assert wc.edge_count() == 3
        win._undo_last_edit()
        assert wc.edge_count() == 4

        # 5. Persistence across close & reopen
        wc.flush_save()
        wc.done_btn.click()
        app.processEvents()
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        assert wc.edge_count() == 4

        # 6. Delete node removes its attached edges cleanly (real file untouched)
        by_path2 = {Path(n.file_path()): n for n in wc._nodes_by_id.values()}
        wc.scene.clearSelection()
        by_path2[fc].setSelected(True)
        win._on_delete_action()
        app.processEvents()
        assert wc.node_count() == 3
        assert wc.edge_count() == 2  # only A->B and B->D remain
        assert fc.is_file()

        # 7. Workspace delete + undo preserves remaining nodes & edges
        wf_id = wc.workflow_id()
        wc.done_btn.click()
        app.processEvents()
        snap = store.delete_workspace(ws["id"])
        assert len(store.list_workflow_edges(wf_id)) == 0
        store.restore_workspace_snapshot(snap)
        assert len(store.list_workflow_edges(wf_id)) == 2

        # 8. Original files untouched
        for p, h in hashes.items():
            assert _sha256(p) == h
    finally:
        win.close()
        app.processEvents()
