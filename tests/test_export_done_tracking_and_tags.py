"""Tests for export-backed Done status lifecycle and Style Tags commit/delete fixes."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.prompt_export import collect_workspace_prompt_plan, execute_workspace_prompt_plan
from app.ui.explorer_pane import _STATUS_NAME_COLOR
from app.ui.main_window import MainWindow, _bundle_location_reachable
from app.ui.tag_chips import TagChipsEditor


def _pump_until(app: QApplication, predicate, timeout_s: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def _make_png(path: Path) -> bytes:
    img = QImage(32, 24, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    path.parent.mkdir(parents=True, exist_ok=True)
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def test_done_depends_on_export_and_refresh_updates_ui(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    lib = tmp_path / "lib"
    data_root = tmp_path / "data"
    media_dir = data_root / "media"
    out_dir = tmp_path / "exports"
    for d in (lib, data_root, media_dir, out_dir):
        d.mkdir(parents=True, exist_ok=True)

    f_keep = lib / "keep_in_ws.cdr"
    f_remove = lib / "removed_from_ws.cdr"
    f_legacy = lib / "legacy_done.cdr"
    f_offline = lib / "offline_export.cdr"
    f_keep.write_bytes(b"CDR-KEEP")
    f_remove.write_bytes(b"CDR-REMOVE")
    f_legacy.write_bytes(b"CDR-LEGACY")
    f_offline.write_bytes(b"CDR-OFFLINE")

    shot_png = tmp_path / "shot.png"
    png_bytes = _make_png(shot_png)

    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(out_dir),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    data_paths = ensure_data_layout(data_root)
    media_dir = data_paths["media_dir"]
    store = DataStore(data_paths["db_path"], lib)
    ws = store.create_workspace("Export Lifecycle Test")
    store.set_active_workspace(ws["id"])

    r_keep = store.add_workspace_file(f_keep, workspace_id=ws["id"])["record"]
    r_remove = store.add_workspace_file(f_remove, workspace_id=ws["id"])["record"]
    r_legacy = store.get_or_register_file(f_legacy)
    store.save_file_labels(r_keep["id"], note="Keep note!", client_brand="Demo Brand")
    store.save_file_labels(r_remove["id"], note="Remove note!")
    # Legacy Done with NO export record must stay Done forever
    store.save_file_labels(r_legacy["id"], status="done", note="Legacy manual done")
    r_offline = store.get_or_register_file(f_offline)
    store.save_file_labels(r_offline["id"], status="done", note="Offline drive export")

    shot_entry = store.add_workspace_screenshot(
        media_dir, png_bytes, title="Ref Shot", note="Keep shot note", workspace_id=ws["id"]
    )
    shot_id = shot_entry["item_id"]

    # Export #1 containing keep + remove + shot
    plan1 = collect_workspace_prompt_plan(store, media_dir, workspace_id=ws["id"])
    res1 = execute_workspace_prompt_plan(
        plan1,
        out_dir,
        bundle_name="bundle_one",
        include_resources=False,
        include_report_pdf=False,
        include_labels_jsonl=False,
    )
    assert res1.verification["ok"]
    file_ids_1 = [r_keep["id"], r_remove["id"]]
    shot_ids_1 = [shot_id]
    store.mark_exported_items_done(file_ids_1, shot_ids_1)
    store.record_export(str(res1.bundle_dir), res1.mode, file_ids_1, shot_ids_1)

    # Export #2 containing ONLY keep (proves deleting bundle_one keeps keep_in_ws Done!)
    exp2_dir = out_dir / "bundle_two"
    exp2_dir.mkdir()
    store.record_export(str(exp2_dir), "references", [r_keep["id"]], [])

    # Export #3 on an unreachable drive letter (must stay intact & never reset Done on Refresh)
    unreachable_path = r"Q:\__nonexistent_offline_drive__\bundle_offline"
    check_offline = not _bundle_location_reachable(unreachable_path)
    if check_offline:
        store.record_export(unreachable_path, "references", [r_offline["id"]], [])

    # Remove f_remove from the workspace so deleting its last export reverts it to 'unlabeled'
    ws_items = store.list_workspace_items(ws["id"])
    rem_row_id = next(x["workspace_id"] for x in ws_items if x["item_id"] == r_remove["id"])
    store.remove_workspace_item(rem_row_id)

    win = MainWindow(cfg, data_paths, store)
    try:
        win.explorer.navigate_to(lib)
        win.explorer.set_view_mode("list")
        app.processEvents()

        # Before deleting bundle_one: all 3 files show Done green in List view
        row_keep = win.explorer._row_by_path[str(f_keep)]
        row_rem = win.explorer._row_by_path[str(f_remove)]
        row_leg = win.explorer._row_by_path[str(f_legacy)]
        assert win.explorer.table.item(row_keep, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["done"].lower()
        assert win.explorer.table.item(row_rem, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["done"].lower()
        assert win.explorer.table.item(row_leg, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["done"].lower()

        # Delete bundle_one and press Refresh
        shutil.rmtree(res1.bundle_dir)
        assert not res1.bundle_dir.exists()
        win.explorer.refresh()
        QThreadPool.globalInstance().waitForDone(3000)

        assert _pump_until(
            app,
            lambda: store.get_file_record(r_remove["id"])["status"] == "unlabeled",
            timeout_s=4.0,
        )

        # f_keep still exists in bundle_two -> stays Done
        assert store.get_file_record(r_keep["id"])["status"] == "done"
        # f_remove removed from ws and last export deleted -> Unlabeled, note preserved
        rec_rem = store.get_file_record(r_remove["id"])
        assert rec_rem["status"] == "unlabeled"
        assert rec_rem["note"] == "Remove note!"
        # Screenshot still in ws and last export deleted -> In progress, note preserved
        rec_shot = store.get_workspace_screenshot(shot_id)
        assert rec_shot["status"] == "in_progress"
        assert rec_shot["note"] == "Keep shot note"
        # Legacy Done with no export record -> stays Done
        assert store.get_file_record(r_legacy["id"])["status"] == "done"
        # Unreachable export drive -> stays Done
        if check_offline:
            assert store.get_file_record(r_offline["id"])["status"] == "done"

        # List view filename colours updated immediately
        row_rem = win.explorer._row_by_path[str(f_remove)]
        row_keep = win.explorer._row_by_path[str(f_keep)]
        assert win.explorer.table.item(row_rem, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["unlabeled"].lower()
        assert win.explorer.table.item(row_keep, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["done"].lower()

        # Now delete bundle_two and Refresh -> f_keep reverts to In progress (still in workspace)
        shutil.rmtree(exp2_dir)
        win.explorer.refresh()
        QThreadPool.globalInstance().waitForDone(3000)
        assert _pump_until(
            app,
            lambda: store.get_file_record(r_keep["id"])["status"] == "in_progress",
            timeout_s=4.0,
        )
        rec_keep = store.get_file_record(r_keep["id"])
        assert rec_keep["note"] == "Keep note!"
        assert rec_keep["client_brand"] == "Demo Brand"
        assert store.get_file_record(r_legacy["id"])["status"] == "done"

        row_keep = win.explorer._row_by_path[str(f_keep)]
        assert win.explorer.table.item(row_keep, 0).foreground().color().name().lower() == _STATUS_NAME_COLOR["in_progress"].lower()

        # Verify forced Refresh arriving WHILE an export check is in flight queues a re-check!
        exp3_dir = out_dir / "bundle_three"
        exp3_dir.mkdir()
        store.mark_exported_items_done([r_keep["id"]], [])
        store.record_export(str(exp3_dir), "references", [r_keep["id"]], [])
        shutil.rmtree(exp3_dir)
        win._export_check_in_flight = True
        win.explorer.refresh()
        assert win._export_check_pending is True
        win._on_exports_checked([])  # simulate prior check finishing with no missing dirs
        QThreadPool.globalInstance().waitForDone(3000)
        assert _pump_until(
            app,
            lambda: store.get_file_record(r_keep["id"])["status"] == "in_progress",
            timeout_s=4.0,
        )
        assert not win._export_check_pending
    finally:
        win.close()


def test_style_tags_no_half_typed_words_and_delete_suggestion(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    editor = TagChipsEditor()
    editor.set_suggestions(["minimal", "Just an", "foil"])
    emitted: list[str] = []
    editor.tags_changed.connect(emitted.append)

    # Typing partial words MUST NOT emit tags_changed or appear in tags()/text()
    editor.input_edit.setText("Just an")
    assert editor.tags() == []
    assert editor.text() == ""
    assert emitted == []

    editor.input_edit.setText("Just an sie")
    assert editor.tags() == []
    assert emitted == []

    # Typing a comma commits the tag
    editor.input_edit.setText("foil,")
    assert editor.tags() == ["foil"]
    assert emitted == ["foil"]

    # Pressing Enter commits the tag
    editor.input_edit.setText("emboss")
    editor.input_edit.returnPressed.emit()
    assert editor.tags() == ["foil", "emboss"]

    # Leaving the field (editingFinished) commits the tag
    editor.input_edit.setText("clean size")
    editor.input_edit.editingFinished.emit()
    assert editor.tags() == ["foil", "emboss", "clean size"]

    # Deleting bad suggestion removes it from tags, file labels, and workspace labels
    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "cover.cdr"
    sample.write_bytes(b"CDR")
    store = DataStore(tmp_path / "db.sqlite", lib)
    try:
        frec = store.get_or_register_file(sample)
        store.save_file_labels(frec["id"], style_tags_raw="Just an, minimal, Just an sie")
        ws = store.create_workspace("Tags WS")
        store.save_workspace_labels(ws["id"], style_tags_raw="Just an sie, foil")

        assert "Just an" in store.list_all_tags()
        assert "Just an sie" in store.list_all_tags()

        res = store.delete_tag_suggestion("Just an sie")
        assert res["files_updated"] == 1
        assert res["workspaces_updated"] == 1
        remaining = store.list_all_tags()
        assert "Just an sie" not in remaining
        assert "minimal" in remaining
        assert "foil" in remaining
        assert store.get_file_record(frec["id"])["style_tags_raw"] == "Just an, minimal"
        assert store.get_workspace(ws["id"])["style_tags_raw"] == "foil"
    finally:
        store.close()
    app.processEvents()
