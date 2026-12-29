"""Offscreen PySide6 smoke test for Phase 1 MainWindow."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.backup import list_backups, verify_backup_dir
from app.services.filesystem import compute_sha256
from app.ui.main_window import MainWindow


def _write_synthetic_cdr(path: Path) -> None:
    img = Image.new("RGB", (90, 50), (240, 210, 170))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("previews/thumbnail.png", buf.getvalue())


def test_mainwindow_browse_label_autosave_and_close_backup(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    lib_root = tmp_path / "CDR_LIB"
    folder = lib_root / "2026" / "Synth"
    folder.mkdir(parents=True)
    cdr = folder / "cover_a.cdr"
    _write_synthetic_cdr(cdr)
    before_hash = compute_sha256(cdr)

    data_paths = ensure_data_layout(tmp_path / "local_appdata")
    (data_paths["media_dir"] / "clip.png").write_bytes(b"synthetic-media")
    backup_dir = tmp_path / "x_backups"

    cfg = AppConfig(
        library_root=str(lib_root),
        backup_dir=str(backup_dir),
        backup_retention=5,
        auto_backup_on_close=True,
        last_folder=str(folder),
        view_mode="list",
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], cfg.library_root)
    win = MainWindow(cfg, data_paths, store)

    assert win.explorer.visible_count() == 1
    win.inspector.show_selection([cdr])
    win.inspector.client_edit.setText("Synth Brand")
    win.inspector.note_edit.setPlainText("Smoke test note.")
    idx = win.inspector.status_combo.findData("done")
    win.inspector.status_combo.setCurrentIndex(idx)
    win.inspector.flush_save()

    # Toggle thumbnail grid view and back
    win.explorer.set_view_mode("grid")
    assert win.explorer.view_mode == "grid"
    win.explorer.set_view_mode("list")

    # Verify NO top toolbar and dedicated References / Resources export buttons
    from PySide6.QtWidgets import QPushButton, QToolBar

    assert win.findChildren(QToolBar) == []
    assert win.workspace_inspector.export_refs_btn.text() == "References"
    assert win.workspace_inspector.export_res_btn.text() == "Resources"
    assert win.workspace_inspector.export_refs_btn.toolTip() == "Export with References"
    assert win.workspace_inspector.export_res_btn.toolTip() == "Export with Resources"
    assert not win.explorer.list_view_btn.icon().isNull()
    assert not win.explorer.grid_view_btn.icon().isNull()
    assert win.explorer.list_view_btn.text() == ""
    assert win.explorer.grid_view_btn.text() == ""
    assert "List" in win.explorer.list_view_btn.toolTip()
    assert "Thumbnails" in win.explorer.grid_view_btn.toolTip()

    # Closing triggers auto-backup of DB + media
    win.close()
    app.processEvents()

    backups = list_backups(backup_dir)
    assert len(backups) == 1
    ok, msg = verify_backup_dir(backups[0]["path"])
    assert ok, msg
    assert backups[0]["media_count"] == 1

    # Verify persistence after reopen
    reopened = DataStore(data_paths["db_path"], cfg.library_root)
    rec = reopened.get_file_by_path(cdr)
    assert rec is not None
    assert rec["status"] == "done"
    assert rec["client_brand"] == "Synth Brand"
    assert rec["note"] == "Smoke test note."
    reopened.close()

    # Original file completely untouched
    assert compute_sha256(cdr) == before_hash
