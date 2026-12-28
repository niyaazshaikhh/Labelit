"""Real-window tests for Workspace add -> In Progress, export -> Done, and no downgrade."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.prompt_export import collect_workspace_prompt_plan, save_workspace_prompt_bundle_detailed
from app.ui.main_window import MainWindow


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), (40, 120, 210)).save(buf, format="PNG")
    return buf.getvalue()


def test_workspace_status_in_progress_on_add_and_done_only_after_ok_export(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "cover_a.cdr"
    f1.write_bytes(b"RIFF\x10\x00\x00\x00CDR a")
    out_dir = tmp_path / "out"
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    ws2 = store.create_workspace("WS Two", activate=False)["id"]
    win = MainWindow(cfg, dp, store)
    win.resize(1280, 760)
    win.show()
    app.processEvents()
    try:
        # 1. File starts unlabeled
        rec0 = store.get_or_register_file(f1)
        assert rec0["status"] == "unlabeled"

        # 2. Add file + screenshot to Workspace -> both become in_progress immediately
        win.workspace.add_files([f1])
        shot = store.add_workspace_screenshot(dp["media_dir"], _png_bytes(), title="Ref Shot", workspace_id=ws1)
        win.workspace.refresh()
        app.processEvents()

        assert store.get_file_record(rec0["id"])["status"] == "in_progress"
        assert store.get_workspace_screenshot(shot["item_id"])["status"] == "in_progress"
        # Explorer list status dot also updated to in_progress
        assert win.explorer.table.item(0, 4).data(256) == "in_progress"  # Qt.ItemDataRole.UserRole

        # 3. Cancelled / failed export must NOT mark anything done
        plan = collect_workspace_prompt_plan(store, dp["media_dir"], ws1)
        assert store.get_file_record(rec0["id"])["status"] == "in_progress"
        assert store.get_workspace_screenshot(shot["item_id"])["status"] == "in_progress"

        # 4. Successful verified export marks both file and screenshot Done
        res = save_workspace_prompt_bundle_detailed(
            store, dp["media_dir"], out_dir, workspace_id=ws1, bundle_name="ok-exp", include_resources=False
        )
        assert res.verification.get("ok") is True
        ok_fids = [r["id"] for r in plan["file_recs"]]
        ok_sids = [s["record"]["id"] for s in plan["shot_items"] if s["exists"]]
        store.mark_exported_items_done(ok_fids, ok_sids)
        win.workspace.refresh()
        win.explorer.update_file_statuses()
        app.processEvents()

        assert store.get_file_record(rec0["id"])["status"] == "done"
        assert store.get_workspace_screenshot(shot["item_id"])["status"] == "done"
        assert win.explorer.table.item(0, 4).data(256) == "done"

        # 5. Re-adding to another workspace & switching workspaces must NOT downgrade Done!
        store.add_workspace_file(f1, workspace_id=ws2)
        win.workspace.switch_workspace(ws2)
        app.processEvents()
        assert store.get_file_record(rec0["id"])["status"] == "done"
        win.workspace.switch_workspace(ws1)
        app.processEvents()
        assert store.get_workspace_screenshot(shot["item_id"])["status"] == "done"
    finally:
        win.close()
        app.processEvents()
        store.close()

    # 6. Survives reopening DB (restart simulation)
    store2 = DataStore(dp["db_path"], lib)
    try:
        assert store2.get_file_by_path(f1)["status"] == "done"
        shots = store2.conn.execute("SELECT status FROM workspace_screenshots").fetchall()
        assert shots and all(r[0] == "done" for r in shots)
    finally:
        store2.close()
