"""Tests for immediate file status updates across all workspace transitions + Workspace Status label."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.explorer_pane import _STATUS_COLOR, _STATUS_NAME_COLOR
from app.ui.main_window import MainWindow


def test_immediate_status_updates_all_workspace_transitions(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    lib = tmp_path / "lib"
    out_dir = tmp_path / "exports"
    lib.mkdir()
    out_dir.mkdir()
    paths = ensure_data_layout(tmp_path / "data")

    f_auto = lib / "auto.cdr"
    f_shared = lib / "shared.cdr"
    f_manual = lib / "manual.cdr"
    f_stuck = lib / "stuck.cdr"
    f_done = lib / "exported.cdr"
    for p in (f_auto, f_shared, f_manual, f_stuck, f_done):
        p.write_bytes(b"CDR-SYNTH")

    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(out_dir),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    ws1 = store.create_workspace("WS One", activate=True)
    ws2 = store.create_workspace("WS Two")

    # Pre-seed stuck file (auto in_progress, NOT in any workspace) to verify startup repair!
    r_stuck = store.get_or_register_file(f_stuck)
    store.conn.execute("UPDATE files SET status='in_progress', status_manual=0 WHERE id=?", (r_stuck["id"],))
    store.conn.commit()
    store.save_file_labels(r_stuck["id"], status=None, note="Keep stuck note!")

    # Pre-seed manual file with manual status='in_progress' (must stay In progress even outside WS!)
    r_manual = store.get_or_register_file(f_manual)
    store.save_file_labels(r_manual["id"], status="in_progress", status_is_manual=True, note="Manual keep!")

    # Pre-seed exported Done file
    r_done = store.add_workspace_file(f_done, workspace_id=ws1["id"])["record"]
    exp_dir = out_dir / "valid_bundle"
    exp_dir.mkdir()
    store.mark_exported_items_done([r_done["id"]], [])
    store.record_export(str(exp_dir), "references", [r_done["id"]], [])

    win = MainWindow(cfg, paths, store)
    try:
        # 0) Startup fixed the stuck file and kept manual & exported Done intact
        assert store.get_file_record(r_stuck["id"])["status"] == "unlabeled"
        assert store.get_file_record(r_stuck["id"])["note"] == "Keep stuck note!"
        assert store.get_file_record(r_manual["id"])["status"] == "in_progress"
        assert store.get_file_record(r_done["id"])["status"] == "done"

        # Right panel clearly labels Workspace Status
        assert win.workspace_inspector.lbl_ws_status.text() == "Workspace Status"

        win.explorer.navigate_to(lib)
        win.explorer.set_view_mode("list")
        app.processEvents()

        # 1) Add f_auto + f_shared -> In progress immediately in Files List view
        row_auto_add = store.add_workspace_file(f_auto, workspace_id=ws1["id"])
        r_auto_id = row_auto_add["item_id"]
        store.save_file_labels(r_auto_id, status=None, note="Auto note stays!")
        row_shared_1 = store.add_workspace_file(f_shared, workspace_id=ws1["id"])
        r_shared_id = row_shared_1["item_id"]
        store.add_workspace_file(f_shared, workspace_id=ws2["id"])
        win.workspace.refresh()
        win.explorer.update_file_statuses()
        app.processEvents()

        row_i = win.explorer._row_by_path[str(f_auto)]
        assert win.explorer.table.item(row_i, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["in_progress"].lower()

        # 2) Remove f_auto from ws1 -> IMMEDIATELY Unlabeled in DB + Files List + Grid!
        snap = store.remove_workspace_item(row_auto_add["workspace_id"])
        win.workspace.workspace_changed.emit()
        app.processEvents()
        rec_auto = store.get_file_record(r_auto_id)
        assert rec_auto["status"] == "unlabeled"
        assert rec_auto["note"] == "Auto note stays!"
        assert win.explorer.table.item(row_i, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["unlabeled"].lower()

        win.explorer.set_view_mode("grid")
        app.processEvents()
        git_auto = win.explorer._grid_by_path[str(f_auto)]
        assert git_auto.foreground().color().name().lower() == _STATUS_COLOR["unlabeled"].lower()

        # 3) Undo remove -> IMMEDIATELY In progress again!
        assert store.restore_workspace_item_snapshot(snap)
        win.workspace.workspace_changed.emit()
        app.processEvents()
        assert store.get_file_record(r_auto_id)["status"] == "in_progress"
        assert win.explorer._grid_by_path[str(f_auto)].foreground().color().name().lower() == _STATUS_COLOR["in_progress"].lower()

        # 4) Remove f_shared from ws1 only (still in ws2) -> stays In progress
        store.remove_workspace_item(row_shared_1["workspace_id"])
        win.workspace.workspace_changed.emit()
        assert store.get_file_record(r_shared_id)["status"] == "in_progress"

        # 5) Clear ws1 -> f_auto becomes Unlabeled; f_done stays Done; f_manual stays In progress; f_shared still in ws2
        store.clear_workspace(ws1["id"])
        win.workspace.workspace_changed.emit()
        assert store.get_file_record(r_auto_id)["status"] == "unlabeled"
        assert store.get_file_record(r_done["id"])["status"] == "done"
        assert store.get_file_record(r_manual["id"])["status"] == "in_progress"
        assert store.get_file_record(r_shared_id)["status"] == "in_progress"

        # 6) Delete ws2 -> f_shared becomes Unlabeled; Undo delete -> back to In progress!
        ws_snap = store.delete_workspace(ws2["id"])
        win.workspace.workspace_changed.emit()
        assert store.get_file_record(r_shared_id)["status"] == "unlabeled"

        store.restore_workspace_snapshot(ws_snap)
        win.workspace.workspace_changed.emit()
        assert store.get_file_record(r_shared_id)["status"] == "in_progress"

        # 7) Switch workspace triggers Explorer status sync without errors
        win.workspace.active_workspace_changed.emit(ws1["id"])
        app.processEvents()
        assert store.get_file_record(r_manual["id"])["status"] == "in_progress"
        assert store.get_file_record(r_auto_id)["note"] == "Auto note stays!"
    finally:
        win.close()
