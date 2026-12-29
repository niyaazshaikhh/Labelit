"""Tests for Workflow Canvas Phase 8: unified details panel, @-references, status & progress, missing/renamed relink."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workflow_details import format_wf_ref_token


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    img = QImage(96, 64, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def test_workflow_phase8_unified_panel_at_refs_status_and_relink(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    sub = lib / "archive"
    lib.mkdir()
    sub.mkdir()
    f_ok = _make_png(lib / "front_cover.png", "#0078D4")
    f_ren = _make_png(lib / "back_cover.png", "#73C991")
    f_mov = _make_png(lib / "die_sheet.png", "#E2934A")
    f_gone = lib / "missing_logo.cdr"
    f_gone.write_bytes(b"SYNTHETIC_CDR_TEMP_MISSING_XYZ")

    hashes = {
        "ok": _sha256(f_ok),
        "ren": _sha256(f_ren),
        "mov": _sha256(f_mov),
    }

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Phase 8 Details")
    store.add_workspace_file(f_ok, workspace_id=ws["id"])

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
    win.resize(1380, 820)
    win.show()
    app.processEvents()

    try:
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        wc = win._workflow_canvas
        assert wc is not None

        # Add 4 files + 1 step + 1 arrow + 1 group
        wc.add_files([f_ok, f_ren, f_mov, f_gone], scene_pos=QPointF(0, 0))
        step = wc.add_step_node("approval", scene_pos=QPointF(300, 0), title="Final Check")
        assert step is not None
        by_name = {n.title(): n for n in wc._nodes_by_id.values() if hasattr(n, "file_path")}
        n_ok = by_name["front_cover.png"]
        n_ren = by_name["back_cover.png"]
        n_mov = by_name["die_sheet.png"]
        n_gone = by_name["missing_logo.cdr"]

        wc._on_connection_dropped(n_ok.node_id, "out", step.node_id, "in", "")
        edge = next(iter(wc._edges_by_id.values()))
        grp = wc.create_group_from_nodes([n_ok, step], "Review Stage")
        assert grp is not None

        # 1. ONE unified details panel switches cleanly for File, Step, Arrow, and Group
        wc.scene.clearSelection()
        n_ok.setSelected(True)
        app.processEvents()
        assert wc.details_panel.isVisible()
        assert wc.file_panel.isVisible()
        assert not wc.node_panel.isVisible()
        assert not wc.edge_panel.isVisible()
        assert not wc.group_panel.isVisible()
        assert wc.file_inspector is not None
        assert wc.file_inspector.file_title.text() == "front_cover.png"

        # File status change via reused InspectorPane syncs to canvas node + progress pill!
        wc.file_inspector.status_combo.setCurrentIndex(wc.file_inspector.status_combo.findData("done"))
        wc.file_inspector.flush_save()
        app.processEvents()
        assert n_ok.status() == "done"

        # Select Step -> same details panel shows Step page; set status = Done (undoable!)
        wc.scene.clearSelection()
        step.setSelected(True)
        app.processEvents()
        assert wc.details_panel.isVisible() and wc.node_panel.isVisible()
        assert not wc.file_panel.isVisible()
        wc.np_status_combo.setCurrentIndex(wc.np_status_combo.findData("done"))
        app.processEvents()
        assert step.status() == "done"
        assert "2/5 done" in wc.progress_pill._lbl.text()

        # Undo step status -> back to unlabeled
        assert wc.undo() is True
        assert step.status() == "unlabeled"
        assert wc.redo() is True
        assert step.status() == "done"

        # Select Group -> same details panel shows Group page with 2/2 done progress!
        wc.scene.clearSelection()
        grp.setSelected(True)
        app.processEvents()
        assert wc.group_panel.isVisible()
        assert "2/2 done" in wc.gp_progress_pill._lbl.text()
        assert wc.gp_members_list.count() == 2

        # 2. @ reference inside step note jumps straight to referenced file node on canvas!
        wc.scene.clearSelection()
        step.setSelected(True)
        app.processEvents()
        tok = format_wf_ref_token("node", n_ren.node_id, n_ren.title())
        wc.np_note_edit.setPlainText(f"Double-check bleed against {tok} before print.")
        wc._flush_pending_node_meta()
        app.processEvents()
        # Verify canonical storage keeps portable token
        assert tok in wc.np_note_edit.toPlainText()
        # Emit click on the @ link -> jumps & selects back_cover.png and switches panel to File Details
        wc.np_note_edit.ref_clicked.emit("node", n_ren.node_id)
        app.processEvents()
        assert n_ren.isSelected()
        assert wc.file_panel.isVisible()

        # Verify @ popup opens when typing "@" in edge note
        wc.scene.clearSelection()
        edge.setSelected(True)
        app.processEvents()
        assert wc.edge_panel.isVisible()
        wc.ep_note_edit.setPlainText("")
        wc.ep_note_edit.setFocus()
        QTest.keyClicks(wc.ep_note_edit, "@front")
        app.processEvents()
        assert wc.ep_note_edit._popup.isVisible()
        assert wc.ep_note_edit._popup.count() >= 1
        QTest.keyClick(wc.ep_note_edit, Qt.Key.Key_Return)
        app.processEvents()
        assert f"[[wf:node:{n_ok.node_id}|" in wc.ep_note_edit.toPlainText()

        # 3. Missing, Renamed, and Moved copies detected on disk (NEVER mutates real files!)
        f_ren_new = lib / "back_cover_renamed.png"
        f_mov_new = sub / "die_sheet.png"
        f_ren.rename(f_ren_new)
        shutil.move(str(f_mov), str(f_mov_new))
        f_gone.unlink()

        wc.sync_all_nodes()
        assert wc.wait_for_async_checks(4000)
        assert n_gone.is_missing() and n_gone.relocated_path() == ""
        assert n_ren.is_missing() and Path(n_ren.relocated_path()) == f_ren_new
        assert n_mov.is_missing() and Path(n_mov.relocated_path()) == f_mov_new

        # Cancel confirmation -> MUST NOT relink
        monkeypatch.setattr("app.ui.workflow_canvas.ask_confirm", lambda *a, **kw: False)
        wc.scene.clearSelection()
        n_ren.setSelected(True)
        app.processEvents()
        assert wc.relink_banner.isVisible()
        assert wc.relink_confirm_btn.isVisible()
        assert wc._perform_relink(n_ren, f_ren_new) is False
        assert n_ren.is_missing()

        # Confirm relink -> updates record, clears badge, preserves real file SHA-256!
        monkeypatch.setattr("app.ui.workflow_canvas.ask_confirm", lambda *a, **kw: True)
        assert wc._perform_relink(n_ren, f_ren_new) is True
        assert not n_ren.is_missing()
        assert n_ren.title() == "back_cover_renamed.png"
        assert _sha256(f_ren_new) == hashes["ren"]

        assert wc._perform_relink(n_mov, f_mov_new) is True
        assert not n_mov.is_missing()
        assert Path(n_mov.file_path()) == f_mov_new
        assert _sha256(f_mov_new) == hashes["mov"]
        assert _sha256(f_ok) == hashes["ok"]
    finally:
        win.close()
        app.processEvents()
        store.close()
