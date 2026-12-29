"""Tests for Workflow Canvas Phase 2: file nodes, drag/drop, paste, sync, move, delete."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workspace_pane import LABELIT_PATHS_MIME


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    img = QImage(96, 64, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    f_ws = _make_png(lib / "front_cover.png", "#0078D4")
    f_dir = _make_png(lib / "back_cover.png", "#1E8E5A")
    f_exp = _make_png(lib / "explorer_logo.png", "#E2934A")
    f_paste = _make_png(lib / "pasted_sheet.png", "#B180D7")
    hashes = {p: _sha256(p) for p in (f_ws, f_dir, f_exp, f_paste)}

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws1 = store.list_workspaces()[0]
    store.rename_workspace(ws1["id"], "Summer Covers")
    store.add_workspace_file(f_ws, workspace_id=ws1["id"])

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
    win.resize(1360, 800)
    win.show()
    QApplication.processEvents()
    return win, store, ws1, (f_ws, f_dir, f_exp, f_paste), hashes


def _drop_mime(view, mime: QMimeData, viewport_pos: QPoint) -> None:
    enter = QDragEnterEvent(
        viewport_pos,
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), enter)
    drop = QDropEvent(
        QPointF(viewport_pos),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), drop)


def test_workflow_phase2_file_nodes_sources_paste_move_sync(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, store, ws1, (f_ws, f_dir, f_exp, f_paste), hashes = _make_window(tmp_path)
    try:
        # Ensure Workspace card exposes file drag path provider
        ws_card = next(iter(win.workspace._cards_by_row_id.values()))
        assert ws_card._get_drag_paths_for_card if hasattr(ws_card, "_get_drag_paths_for_card") else callable(ws_card._drag_paths_provider)
        assert Path(ws_card._drag_paths_provider(ws_card.workspace_id)[0]) == f_ws

        # Open Workflow Canvas
        win.workspace_inspector.workflow_btn.click()
        QTest.qWait(120)
        app.processEvents()
        wc = win._workflow_canvas
        assert wc is not None
        assert wc.empty_card.isVisible()
        assert wc.ws_source_list.count() == 1
        assert wc.files_source_list.count() == 4

        # 1. Drop from Workspace MIME payload
        m_ws = QMimeData()
        m_ws.setData(LABELIT_PATHS_MIME, str(f_ws).encode("utf-8"))
        m_ws.setUrls([QUrl.fromLocalFile(str(f_ws))])
        _drop_mime(wc.view, m_ws, QPoint(220, 180))
        app.processEvents()
        assert wc.node_count() == 1
        assert not wc.empty_card.isVisible()
        assert wc.select_btn.isChecked()

        # 2. Drop from Files tab (double-click shortcut AND MIME drop)
        wc._set_sources_mode("files")
        app.processEvents()
        m_dir = QMimeData()
        m_dir.setData(LABELIT_PATHS_MIME, str(f_dir).encode("utf-8"))
        m_dir.setUrls([QUrl.fromLocalFile(str(f_dir))])
        _drop_mime(wc.view, m_dir, QPoint(490, 180))
        app.processEvents()
        assert wc.node_count() == 2

        # 3. Drop from Windows Explorer (URLs only, no internal MIME)
        m_exp = QMimeData()
        m_exp.setUrls([QUrl.fromLocalFile(str(f_exp))])
        _drop_mime(wc.view, m_exp, QPoint(220, 320))
        app.processEvents()
        assert wc.node_count() == 3

        # 4. Paste via Ctrl+V handler (Explorer URLs only) + duplicate ignored
        cb = QApplication.clipboard()
        m_paste = QMimeData()
        m_paste.setUrls([QUrl.fromLocalFile(str(f_paste)), QUrl.fromLocalFile(str(f_ws))])
        cb.setMimeData(m_paste)
        win._on_paste_shortcut()
        app.processEvents()
        assert wc.node_count() == 4  # f_ws skipped as duplicate

        # 5. Move node on canvas and verify position autosaves & survives reopen
        first_node = next(n for n in wc._nodes_by_id.values() if Path(n.file_path()) == f_ws)
        target_x, target_y = 312.0, 210.0
        first_node.setPos(QPointF(target_x, target_y))
        QTest.qWait(450)
        app.processEvents()

        wc.done_btn.click()
        app.processEvents()
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        reloaded = next(n for n in wc._nodes_by_id.values() if Path(n.file_path()) == f_ws)
        assert abs(reloaded.pos().x() - target_x) < 1.0
        assert abs(reloaded.pos().y() - target_y) < 1.0

        # 6. Live sync: status update -> Done, export update, file missing on disk
        frec = store.get_or_register_file(f_ws)
        assert reloaded.status() == "in_progress"
        store.mark_exported_items_done([frec["id"]], [])
        win.bus.exports_changed.emit()
        app.processEvents()
        assert reloaded.status() == "done"

        # Workspace removal updates auto status on canvas node immediately
        dir_rec = store.get_or_register_file(f_dir)
        store.conn.execute("UPDATE files SET status = 'in_progress', status_manual = 0 WHERE id = ?", (dir_rec["id"],))
        store.conn.commit()
        win.bus.labels_changed.emit(dir_rec["id"])
        app.processEvents()
        dir_node = next(n for n in wc._nodes_by_id.values() if Path(n.file_path()) == f_dir)
        assert dir_node.status() == "in_progress"

        # Missing file detected live on fs change
        f_exp.unlink()
        win.bus.folder_fs_changed.emit(str(f_exp.parent))
        app.processEvents()
        exp_node = next(n for n in wc._nodes_by_id.values() if Path(n.file_path()) == f_exp)
        assert exp_node.is_missing()

        # 7. Delete selected node removes ONLY from canvas (file stays on disk)
        wc.scene.clearSelection()
        reloaded.setSelected(True)
        win._on_delete_action()
        app.processEvents()
        assert wc.node_count() == 3
        assert f_ws.is_file()

        # 8. Workspace delete + undo preserves remaining workflow nodes
        ws2 = store.create_workspace("Temp Check", is_temp=True, activate=False)
        wf2 = store.get_or_create_default_workflow(ws2["id"])
        store.add_workflow_file_node(wf2["id"], f_paste, x=99.0, y=77.0)
        snap = store.delete_workspace(ws2["id"])
        assert store.conn.execute(
            "SELECT COUNT(*) FROM workflow_nodes WHERE workflow_id = ?", (wf2["id"],)
        ).fetchone()[0] == 0
        store.restore_workspace_snapshot(snap)
        restored_nodes = store.list_workflow_nodes(wf2["id"])
        assert len(restored_nodes) == 1
        assert abs(restored_nodes[0]["x"] - 99.0) < 0.1
        assert abs(restored_nodes[0]["y"] - 77.0) < 0.1

        # 9. Remaining original files untouched (byte-for-byte SHA-256 unchanged)
        for p in (f_ws, f_dir, f_paste):
            assert _sha256(p) == hashes[p]
    finally:
        if app.platformName() == "offscreen":
            app.clipboard().clear()
        win.close()
        app.processEvents()
