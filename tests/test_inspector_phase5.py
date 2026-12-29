"""Inspector Phase 5 tests: export counts & non-destructive collision/skip summary, workflow badge, header menu & clean shutdown."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.prompt_export import collect_workspace_prompt_plan, execute_workspace_prompt_plan
from app.ui.main_window import MainWindow


def _make_png(path: Path, color: str = "#2B7DE9") -> None:
    img = QImage(160, 120, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")


def _make_win(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "front_cover.png"
    f2 = lib / "missing_cover.png"
    _make_png(f1, "#2B7DE9")
    _make_png(f2, "#AA6633")
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        inspector_more_expanded=False,
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 860)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, dp, ws1, f1, f2


def test_export_counts_non_destructive_collision_missing_skip_and_cancel(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, dp, ws1, f1, f2 = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        # At 0 items: plain disabled labels
        assert wi.export_refs_btn.text() == "References"
        assert wi.export_res_btn.text() == "Resources"
        assert not wi.export_refs_btn.isEnabled()

        # Add 2 files -> live count labels (2)
        orig_bytes = f1.read_bytes()
        win.workspace.add_files([f1, f2])
        app.processEvents()
        assert wi.export_refs_btn.text() == "References (2)"
        assert wi.export_res_btn.text() == "Resources (2)"
        assert wi.export_refs_btn.isEnabled()

        # Remove f2 from disk to test honest missing skip summary
        f2.unlink()
        out_dir = tmp_path / "exports"
        out_dir.mkdir()
        plan = collect_workspace_prompt_plan(store, dp["media_dir"], workspace_id=ws1)
        assert any(m.get("kind") == "missing" for m in plan["missing_files"])

        # Export twice to same output_dir -> collision guard creates TWO distinct folders (no overwrite!)
        r1 = execute_workspace_prompt_plan(
            plan, out_dir, bundle_name="Demo", include_resources=True, include_report_pdf=False, include_labels_jsonl=True
        )
        r2 = execute_workspace_prompt_plan(
            plan, out_dir, bundle_name="Demo", include_resources=True, include_report_pdf=False, include_labels_jsonl=True
        )
        assert r1.bundle_dir != r2.bundle_dir
        assert r1.bundle_dir.is_dir() and r2.bundle_dir.is_dir()
        assert f1.exists() and f1.read_bytes() == orig_bytes  # originals untouched!

        # Export status bar shows honest result + Open Folder button + cancel hook
        wi.show_export_result("Exported 1 · Skipped 1 missing", str(r1.bundle_dir), has_warning=True)
        assert wi.export_status_bar.isVisible()
        assert wi.export_open_folder_btn.isVisible()
        assert "Skipped 1 missing" in wi.export_status_lbl.text()

        cancelled = {"flag": False}
        wi.set_export_progress("Copying…", cancel_cb=lambda: cancelled.__setitem__("flag", True))
        assert wi.export_cancel_btn.isVisible()
        assert wi.cancel_active_export() is True
        assert cancelled["flag"] is True
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_workflow_btn_badge_active_state_and_tab_focus(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _dp, ws1, _f1, _f2 = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        # Initially 0 workflow nodes -> badge hidden
        wi.update_workflow_badge()
        assert not wi.workflow_count_badge.isVisible()

        # Create workflow + 2 nodes -> badge appears with live count & tooltip
        wf = store.get_or_create_default_workflow(ws1)
        store.add_workflow_node(wf["id"], node_kind="step", title="Design")
        store.add_workflow_node(wf["id"], node_kind="step", title="Dai")
        wi.update_workflow_badge()
        assert wi.workflow_count_badge.isVisible()
        assert wi.workflow_count_badge.text() == "2"
        assert "2 linked nodes" in wi.workflow_btn.toolTip()

        # Active state highlight toggles cleanly
        wi.set_workflow_active(True)
        assert wi.workflow_btn.isChecked()
        wi.set_workflow_active(False)
        assert not wi.workflow_btn.isChecked()

        # Tab order includes workflow_btn -> insp_more_btn -> at_link_btn
        wi.title_edit.setFocus()
        QTest.keyClick(wi.title_edit, Qt.Key.Key_Tab)
        app.processEvents()
        assert app.focusWidget() is wi.workflow_btn
        QTest.keyClick(wi.workflow_btn, Qt.Key.Key_Tab)
        app.processEvents()
        assert app.focusWidget() is wi.insp_more_btn
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_copy_metadata_summary_clear_metadata_and_shutdown(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _dp, ws1, f1, _f2 = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        win.workspace.add_files([f1])
        store.save_workspace_labels(
            ws1,
            status="in_progress",
            client_brand="Demo Studio",
            product="Notebook",
            design_type="Cover",
            production_type="Dai",
            approval_status="Approved",
            style_tags_raw="minimal, foil",
            note="Keep 2 mm foil margin.",
        )
        wi.load_workspace(ws1)
        app.processEvents()

        # Copy Metadata Summary formats clean production brief
        summary = wi.copy_metadata_summary()
        assert QApplication.clipboard().text() == summary
        assert "Client / Brand: Demo Studio" in summary
        assert "Production: Dai" in summary
        assert "Approval: Approved" in summary
        assert "Style Tags: minimal, foil" in summary
        assert "Keep 2 mm foil margin." in summary

        # Clear Metadata resets metadata fields WITHOUT removing workspace references or disk files
        assert wi.clear_metadata_with_confirm(clear_note=False) is True
        app.processEvents()
        assert wi.status_combo.currentData() == "unlabeled"
        assert wi.client_edit.text() == ""
        assert wi.product_combo.currentText() == ""
        assert wi.tags_edit.text() == ""
        assert "Keep 2 mm foil margin." in wi.note_edit.toPlainText()
        assert len(store.list_workspace_items(ws1)) == 1
        assert f1.exists()
        assert "Dai" not in wi.more_details.toggle_btn.text()

        # Clean shutdown cancels any active export callback
        flag = {"cancelled": False}
        wi.set_export_progress("Working…", cancel_cb=lambda: flag.__setitem__("cancelled", True))
        wi.shutdown()
        assert flag["cancelled"] is True
    finally:
        win.close()
        app.processEvents()
        store.close()
