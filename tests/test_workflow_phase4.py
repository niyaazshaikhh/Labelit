"""Tests for Workflow Canvas Phase 4: edge labels, suggestions, notes, non-overlap, undo, reconnect."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workflow_canvas import COMMON_EDGE_LABELS, NODE_H, NODE_W


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    img = QImage(80, 56, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def test_workflow_phase4_edge_labels_notes_overlap_undo_reconnect(tmp_path: Path):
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

        wc.add_files([fa], scene_pos=QPointF(-280.0, 0.0))
        wc.add_files([fb], scene_pos=QPointF(20.0, -90.0))
        wc.add_files([fc], scene_pos=QPointF(20.0, 90.0))
        wc.add_files([fd], scene_pos=QPointF(320.0, 0.0))
        wc.fit_to_view()
        app.processEvents()
        by_p = {Path(n.file_path()): n for n in wc._nodes_by_id.values()}
        na, nb, nc, nd = by_p[fa], by_p[fb], by_p[fc], by_p[fd]

        wc._on_connection_dropped(na.node_id, "out", nb.node_id, "in", "")
        wc._on_connection_dropped(na.node_id, "out", nc.node_id, "in", "")
        wc._on_connection_dropped(nb.node_id, "out", nd.node_id, "in", "")
        app.processEvents()

        e_ab = next(e for e in wc._edges_by_id.values() if e.target_node_id == nb.node_id)
        e_ac = next(e for e in wc._edges_by_id.values() if e.target_node_id == nc.node_id)
        e_bd = next(e for e in wc._edges_by_id.values() if e.source_node_id == nb.node_id)

        # 1. Common suggestions always available
        sugs = wc._edge_label_suggestions()
        for c_lbl in COMMON_EDGE_LABELS:
            assert c_lbl in sugs

        # 2. Inline label popup: Esc cancels without changing label or closing canvas
        wc.open_inline_label_editor(e_ab.edge_id)
        app.processEvents()
        assert wc.label_popup.isVisible()
        wc.label_popup.edit.setText("should cancel")
        win._on_escape()
        app.processEvents()
        assert not wc.label_popup.isVisible()
        assert win.is_workflow_active()
        assert e_ab.label == ""

        # 3. Inline label popup: Enter saves
        wc.open_inline_label_editor(e_ab.edge_id)
        wc.label_popup.edit.setText("approved, send to Dai")
        QTest.keyClick(wc.label_popup.edit, Qt.Key.Key_Return)
        app.processEvents()
        assert not wc.label_popup.isVisible()
        assert e_ab.label == "approved, send to Dai"

        # 4. Recent label now appears first in suggestions!
        assert wc._edge_label_suggestions()[0] == "approved, send to Dai"

        # 5. Right side panel shows selected edge and autosaves longer note
        assert wc.edge_panel.isVisible()
        wc.ep_note_edit.setPlainText("Keep 2 mm foil margin before cutting die.")
        QTest.qWait(450)
        app.processEvents()
        assert e_ab.note == "Keep 2 mm foil margin before cutting die."
        assert e_ab.has_badge()

        # Label & note on second and third edges
        wc.open_inline_label_editor(e_ac.edge_id)
        wc.label_popup.edit.setText("changes needed")
        QTest.keyClick(wc.label_popup.edit, Qt.Key.Key_Return)
        wc.open_inline_label_editor(e_bd.edge_id)
        wc.label_popup.edit.setText("send to Sheet")
        QTest.keyClick(wc.label_popup.edit, Qt.Key.Key_Return)
        app.processEvents()

        # 6. Anti-overlap check at 100% AND zoomed out (40%)
        for z in (1.0, 0.4):
            wc.view.set_zoom(z, anchor_center=True)
            app.processEvents()
            node_rects = [
                QRectF(n.pos().x(), n.pos().y(), NODE_W, NODE_H)
                for n in wc._nodes_by_id.values()
            ]
            pill_rects = [e._pill_rect for e in wc._edges_by_id.values() if e.has_badge()]
            assert len(pill_rects) == 3
            for i, pr in enumerate(pill_rects):
                for nr in node_rects:
                    assert pr.intersected(nr).isEmpty(), f"Pill overlapped node at zoom={z}"
                for j in range(i + 1, len(pill_rects)):
                    assert pr.intersected(pill_rects[j]).isEmpty(), f"Pills overlapped at zoom={z}"

        # 7. Undo reverts label edit
        wc.undo()
        app.processEvents()
        assert e_bd.label == ""
        # Restore label for delete/reconnect checks
        wc.open_inline_label_editor(e_bd.edge_id)
        wc.label_popup.edit.setText("send to Sheet")
        QTest.keyClick(wc.label_popup.edit, Qt.Key.Key_Return)
        app.processEvents()

        # 8. Reconnect preserves label & note
        saved_l, saved_n = e_ab.label, e_ab.note
        wc._on_connection_dropped(na.node_id, "out", nd.node_id, "in", e_ab.edge_id)
        app.processEvents()
        assert e_ab.target_node_id == nd.node_id
        assert e_ab.label == saved_l
        assert e_ab.note == saved_n

        # 9. Delete & undo restores label & note too!
        wc.scene.clearSelection()
        e_ab.setSelected(True)
        wc.delete_selected_nodes()
        app.processEvents()
        assert wc.edge_count() == 2
        wc.undo()
        app.processEvents()
        assert wc.edge_count() == 3
        restored = wc._edges_by_id[e_ab.edge_id]
        assert restored.label == saved_l
        assert restored.note == saved_n

        # 10. Persists across close & reopen
        wc.flush_save()
        wc.done_btn.click()
        app.processEvents()
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        reloaded = wc._edges_by_id[e_ab.edge_id]
        assert reloaded.label == saved_l
        assert reloaded.note == saved_n

        # Originals byte-for-byte unchanged
        for p, h in hashes.items():
            assert _sha256(p) == h
    finally:
        win.close()
        app.processEvents()
