"""Tests for Workflow Canvas Phase 6: multi-select, copy/paste/duplicate, undo/redo, align/distribute/snap, and named groups."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsView

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.ui.workflow_canvas import GRID_SIZE, WorkflowCanvasPane


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_pane(tmp_path: Path) -> tuple[WorkflowCanvasPane, DataStore, dict, list[Path]]:
    _app()
    paths = ensure_data_layout(tmp_path / "data")
    lib = tmp_path / "lib"
    lib.mkdir()
    files = []
    for name, body in (
        ("cover_front.cdr", b"SYNTH_CDR_FRONT_12345"),
        ("cover_back.cdr", b"SYNTH_CDR_BACK_67890"),
        ("die_cut.cdr", b"SYNTH_CDR_DIE_ABCDE"),
    ):
        p = lib / name
        p.write_bytes(body)
        files.append(p)

    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    pane = WorkflowCanvasPane(store)
    pane.resize(1200, 760)
    pane.open_for_workspace(ws["id"], ws["name"])
    return pane, store, ws, files


def test_phase6_multiselect_copy_paste_duplicate_undo_redo(tmp_path: Path) -> None:
    pane, store, ws, files = _make_pane(tmp_path)
    before_hashes = {f: _sha256(f) for f in files}

    try:
        # Rubber-band selection configured on view in Select mode
        assert pane.view.dragMode() == QGraphicsView.DragMode.RubberBandDrag
        assert pane.view.rubberBandSelectionMode() == Qt.ItemSelectionMode.IntersectsItemShape

        # Add 2 files + undo/redo add_files
        added, skipped = pane.add_files(files[:2], scene_pos=QPointF(200, 150))
        assert added == 2 and skipped == 0
        assert len(pane._nodes_by_id) == 2
        assert pane.undo() is True
        assert len(pane._nodes_by_id) == 0
        assert pane.redo() is True
        assert len(pane._nodes_by_id) == 2

        # Add step node + connect with label & note
        n1, n2 = list(pane._nodes_by_id.values())
        n1.setPos(0, 0)
        n2.setPos(300, 0)
        step = pane.add_step_node("approval", scene_pos=QPointF(150, 160))
        assert step is not None
        pane._on_connection_dropped(n1.node_id, "out", n2.node_id, "in", "")
        assert len(pane._edges_by_id) == 1
        edge = next(iter(pane._edges_by_id.values()))
        store.update_workflow_edge_meta(edge.edge_id, label="approved", note="Send to Dai")
        edge.set_meta("approved", "Send to Dai")

        # Ctrl+A selects all nodes
        QTest.keyClick(pane, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        assert len(pane.scene.selectedItems()) >= 3

        # Duplicate preserves internal edge + label + note with fresh IDs
        dup_n = pane.duplicate_selected()
        assert dup_n == 3
        assert len(pane._nodes_by_id) == 6
        assert len(pane._edges_by_id) == 2
        copied_edges = [e for e in pane._edges_by_id.values() if e.edge_id != edge.edge_id]
        assert len(copied_edges) == 1
        ce = copied_edges[0]
        assert ce.label == "approved"
        assert ce.note == "Send to Dai"
        assert ce.source_node_id not in (n1.node_id, n2.node_id)
        assert ce.target_node_id not in (n1.node_id, n2.node_id)

        # Undo + redo duplicate
        assert pane.undo() is True
        assert len(pane._nodes_by_id) == 3
        assert len(pane._edges_by_id) == 1
        assert pane.redo() is True
        assert len(pane._nodes_by_id) == 6
        assert len(pane._edges_by_id) == 2

        # Separate copy + paste
        pane.scene.clearSelection()
        n1.setSelected(True)
        n2.setSelected(True)
        assert pane.copy_selected() == 2
        assert pane.paste_canvas_clipboard() == 2
        assert len(pane._nodes_by_id) == 8
        assert len(pane._edges_by_id) == 3

        # Delete ALL selected (currently the 2 newly pasted nodes + their connecting edge) + undo + redo
        assert pane.delete_selected_nodes() >= 2
        assert len(pane._nodes_by_id) == 6
        assert len(pane._edges_by_id) == 2
        assert pane.undo() is True
        assert len(pane._nodes_by_id) == 8
        assert len(pane._edges_by_id) == 3
        assert pane.redo() is True
        assert len(pane._nodes_by_id) == 6
        assert len(pane._edges_by_id) == 2

        # Originals byte-for-byte untouched
        for f, h in before_hashes.items():
            assert f.exists()
            assert _sha256(f) == h
    finally:
        pane.flush_save()
        store.close()


def test_phase6_align_distribute_snap_and_groups(tmp_path: Path) -> None:
    pane, store, ws, files = _make_pane(tmp_path)
    before_hashes = {f: _sha256(f) for f in files}

    try:
        pane.add_files(files, scene_pos=QPointF(0, 0))
        nodes = list(pane._nodes_by_id.values())
        assert len(nodes) == 3
        n1, n2, n3 = nodes
        n1.setPos(10, 15)
        n2.setPos(140, 85)
        n3.setPos(500, 210)

        # Align Left + undo + redo
        pane.select_all()
        assert pane.align_selected("left") is True
        assert n1.pos().x() == n2.pos().x() == n3.pos().x() == 10.0
        assert pane.undo() is True
        assert abs(n2.pos().x() - 140.0) < 0.1
        assert pane.redo() is True
        assert n1.pos().x() == n2.pos().x() == n3.pos().x() == 10.0

        # Align Top
        assert pane.align_selected("top") is True
        assert n1.pos().y() == n2.pos().y() == n3.pos().y() == 15.0

        # Space Horizontally (distribute)
        n1.setPos(0, 100)
        n2.setPos(260, 100)
        n3.setPos(900, 100)
        pane.select_all()
        assert pane.distribute_selected("horizontal") is True
        xs = sorted(n.pos().x() for n in nodes)
        gap1 = xs[1] - (xs[0] + n1.card_size()[0])
        gap2 = xs[2] - (xs[1] + n2.card_size()[0])
        assert abs(gap1 - gap2) < 0.5
        assert pane.undo() is True
        assert abs(n2.pos().x() - 260.0) < 0.1

        # Snap to 24 px grid on drag end
        pane.snap_btn.setChecked(True)
        pane._on_move_drag_started()
        n1.setPos(37, 59)
        pane._on_move_drag_finished()
        assert abs(n1.pos().x() % GRID_SIZE) < 0.01
        assert abs(n1.pos().y() % GRID_SIZE) < 0.01
        assert pane.undo() is True

        # Named group "Approval stage" moves members together
        pane.scene.clearSelection()
        n1.setSelected(True)
        n2.setSelected(True)
        grp = pane.create_group_from_nodes([n1, n2], "Approval stage")
        assert grp is not None
        assert grp.title() == "Approval stage"
        assert set(grp.member_ids()) == {n1.node_id, n2.node_id}

        old_n1 = QPointF(n1.pos())
        old_n2 = QPointF(n2.pos())
        old_n3 = QPointF(n3.pos())
        old_grp = QPointF(grp.pos())

        pane.scene.clearSelection()
        grp.setSelected(True)
        pane._on_move_drag_started()
        grp.setPos(old_grp + QPointF(120, 48))
        pane._on_move_drag_finished()

        assert abs((n1.pos().x() - old_n1.x()) - 120.0) < 0.1 or abs((n1.pos().x() - old_n1.x()) - round((old_n1.x() + 120.0) / GRID_SIZE) * GRID_SIZE + old_n1.x()) < 0.1
        # Unrelated n3 must NOT move!
        assert abs(n3.pos().x() - old_n3.x()) < 0.1
        assert abs(n3.pos().y() - old_n3.y()) < 0.1

        # Turn snap off & verify exact delta move + undo/redo
        pane.snap_btn.setChecked(False)
        cur_n1 = QPointF(n1.pos())
        cur_n2 = QPointF(n2.pos())
        cur_g = QPointF(grp.pos())
        pane._on_move_drag_started()
        grp.setPos(cur_g + QPointF(50, 30))
        pane._on_move_drag_finished()
        assert abs((n1.pos().x() - cur_n1.x()) - 50.0) < 0.1
        assert abs((n2.pos().y() - cur_n2.y()) - 30.0) < 0.1
        assert pane.undo() is True
        assert abs(n1.pos().x() - cur_n1.x()) < 0.1
        assert abs(grp.pos().x() - cur_g.x()) < 0.1
        assert pane.redo() is True
        assert abs((n1.pos().x() - cur_n1.x()) - 50.0) < 0.1

        # Persist across reload
        pane.flush_save()
        pane.open_for_workspace(ws["id"], ws["name"])
        assert len(pane._groups_by_id) == 1
        reloaded_grp = next(iter(pane._groups_by_id.values()))
        assert reloaded_grp.title() == "Approval stage"
        assert set(reloaded_grp.member_ids()) == {n1.node_id, n2.node_id}

        # Ungroup keeps member nodes + undo/redo restores group
        pane.scene.clearSelection()
        reloaded_grp.setSelected(True)
        assert pane.delete_selected_nodes() == 1
        assert len(pane._groups_by_id) == 0
        assert len(pane._nodes_by_id) == 3
        assert pane.undo() is True
        assert len(pane._groups_by_id) == 1
        assert pane.redo() is True
        assert len(pane._groups_by_id) == 0

        # Restore group then atomic delete group + nodes together + undo/redo
        assert pane.undo() is True
        pane.select_all()
        assert pane.delete_selected_nodes() == 4  # 3 nodes + 1 group
        assert len(pane._nodes_by_id) == 0
        assert len(pane._groups_by_id) == 0
        assert pane.undo() is True
        assert len(pane._nodes_by_id) == 3
        assert len(pane._groups_by_id) == 1

        # Originals byte-for-byte untouched
        for f, h in before_hashes.items():
            assert f.exists()
            assert _sha256(f) == h
    finally:
        pane.flush_save()
        store.close()
