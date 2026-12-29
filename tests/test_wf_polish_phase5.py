"""Tests for Workflow Canvas Polish Phase 5:
- ExportWorkflowDialog displays distinct Missing vs Offline SMB counts and copy-only safety note
- Non-blocking async export runs off UI thread with inline wf_export_bar progress, Cancel, and Open Folder
- Earlier export bundle folders are never overwritten (auto-numbered / unique)
- Clean shutdown() while an export worker is running
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.workflow_export import collect_workflow_file_paths, export_workflow_bundle
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors
from app.ui.workflow_canvas import _FileNodeItem
from app.ui.workflow_export_dialog import ExportWorkflowDialog


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    out = tmp_path / "exports"
    lib.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    f_ok = lib / "cover_ok.png"
    f_ok.write_bytes(b"synthetic-ok-image-data-123456")
    f_miss = lib / "cover_gone.png"
    f_miss.write_bytes(b"gone-soon")

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "WF Phase 5")
    store.add_workspace_file(f_ok, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(out),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    win.workspace_inspector.workflow_btn.click()
    QApplication.processEvents()
    wc = win._workflow_canvas
    assert wc is not None
    return win, wc, store, lib, out, f_ok, f_miss


def test_export_dialog_shows_distinct_missing_and_offline_counts():
    app = QApplication.instance() or QApplication([])
    dlg = ExportWorkflowDialog(
        default_name="Summer",
        default_dir=r"C:\Temp\out",
        file_count=5,
        total_bytes=2048,
        missing_count=2,
        offline_count=1,
    )
    assert dlg.missing_warn_lbl is not None
    assert "Missing: 2" in dlg.missing_warn_lbl.text()
    assert dlg.offline_warn_lbl is not None
    assert "Offline SMB: 1" in dlg.offline_warn_lbl.text()
    dlg.close()
    app.processEvents()


def test_async_export_open_folder_no_overwrite_and_missing_vs_offline(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, store, _lib, out, f_ok, f_miss = _make_window(tmp_path)
    try:
        orig_hash = _sha256(f_ok)
        wc.add_files([f_ok, f_miss], scene_pos=QPointF(80, 120))
        wc.add_step_node("design", scene_pos=QPointF(380, 120))
        f_miss.unlink()

        by_name = {it.title(): it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem)}
        by_name["cover_gone.png"].set_health_state("missing", "File not found on disk")

        # Add synthetic offline SMB node (cached offline state — zero blocking!)
        smb_p = r"\\192.0.2.1\shareead\off.cdr"
        rec_off = store.add_workflow_file_node(wc.workflow_id(), smb_p, x=640, y=120)[0]
        off_it = _FileNodeItem(rec_off, theme_eff="dark", colors=theme_colors("dark"))
        off_it._file_path = smb_p
        off_it.set_health_state("offline", "Unreachable SMB")
        wc._register_node_item(off_it)

        entries = collect_workflow_file_paths(
            store, wc.workflow_id(), health_states=wc._cached_health_states()
        )
        assert sum(1 for e in entries if e["health"] == "missing") == 1
        assert sum(1 for e in entries if e["health"] == "offline") == 1

        # First async export (Resources mode)
        b1 = wc.start_async_export(bundle_name="Bundle Demo", out_dir=out, include_resources=True)
        assert b1 is not None
        assert wc.wait_for_export(5000)
        assert wc.wf_export_bar.isVisible()
        msg = wc.wf_export_msg_lbl.text()
        assert "1 file(s) copied" in msg
        assert "1 missing skipped" in msg
        assert "1 offline skipped" in msg
        assert wc.wf_export_open_btn.isVisible()
        assert _sha256(f_ok) == orig_hash

        # Open Folder button calls reveal_in_windows_explorer(bundle_dir)
        with patch("app.ui.workflow_canvas.reveal_in_windows_explorer") as mock_rev:
            wc.wf_export_open_btn.click()
            mock_rev.assert_called_once_with(b1)

        # Second export MUST create a new folder (never overwrite earlier output!)
        b2 = wc.start_async_export(bundle_name="Bundle Demo", out_dir=out, include_resources=False)
        assert b2 is not None and b2 != b1
        assert wc.wait_for_export(5000)
        assert b1.is_dir() and b2.is_dir()
    finally:
        win.close()
        app.processEvents()


def test_export_cancel_and_clean_shutdown(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, store, _lib, out, f_ok, _f_miss = _make_window(tmp_path)
    try:
        orig_hash = _sha256(f_ok)
        wc.add_files([f_ok], scene_pos=QPointF(80, 120))

        # Pre-cancelled event stops export cleanly before copying
        ev = threading.Event()
        ev.set()
        res = export_workflow_bundle(
            store, wc.workflow_id(), out, bundle_name="Cancel Test", include_resources=True, cancel_event=ev
        )
        assert res.cancelled is True
        assert res.copied_files == 0
        assert _sha256(f_ok) == orig_hash

        # Shutdown cancels any running export & waits cleanly without hanging
        started = threading.Event()
        release = threading.Event()

        def _slow_export(*args, **kwargs):
            started.set()
            release.wait(timeout=2.0)
            from app.services.workflow_export import WorkflowExportResult
            return WorkflowExportResult(bundle_dir=out, mode="resources", cancelled=True)

        with patch("app.services.workflow_export.export_workflow_bundle", side_effect=_slow_export):
            wc.start_async_export(bundle_name="Slow Demo", out_dir=out, include_resources=True)
            started.wait(timeout=1.0)
            assert wc._export_running is True
            wc.cancel_active_export()
            assert wc._export_cancel_event.is_set()
            release.set()
            wc.shutdown()
            assert wc._shutting_down is True
            assert wc._export_running is False
    finally:
        win.close()
        app.processEvents()
