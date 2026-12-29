"""Tests for Workflow Canvas Phase 9: templates (no files), multiple workflows per workspace, undo delete, and Job links."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_workflow_phase9_legacy_migration_keeps_existing_first(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    paths = ensure_data_layout(tmp_path / "data")
    # Build a legacy DB with workflows table missing `job_id` column and NO `workflow_templates`
    conn = sqlite3.connect(str(paths["db_path"]))
    conn.executescript(
        """
        CREATE TABLE workflows (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            name TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 1,
            viewport_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO workflows(id, workspace_id, name, is_default, viewport_json, created_at, updated_at)
        VALUES ('wf-old-1', 'ws-1', 'My Existing Flow', 1, '{"zoom":1.2,"cx":10,"cy":20}', '2026-01-01', '2026-01-01');
        """
    )
    conn.commit()
    conn.close()

    store = DataStore(paths["db_path"], lib)
    try:
        wfs = store.list_workflows("ws-1")
        assert len(wfs) == 1
        assert wfs[0]["id"] == "wf-old-1"
        assert wfs[0]["name"] == "My Existing Flow"
        assert wfs[0]["is_default"] == 1
        assert wfs[0]["job_id"] == ""
        assert store.list_workflow_templates() == []
    finally:
        store.close()


def test_workflow_phase9_templates_multi_workflows_and_job_links(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "secret_client_cover.cdr"
    f1.write_bytes(b"SYNTH_CDR_BYTES_TEMPLATE_STRIP")
    orig_hash = _sha256(f1)

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Summer Covers")
    job = store.create_group("Launch Cover", kind="job")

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

        # Existing workflow kept as first default item
        wf1_id = wc.workflow_id()
        assert wc.wf_combo.count() == 1
        assert wc.wf_combo.itemData(0) == wf1_id

        # Populate wf1 with a file node, two steps (one with attached file), an arrow (label+note), sticky note, and group
        wc.add_files([f1], scene_pos=QPointF(0, 0))
        s_des = wc.add_step_node("design", scene_pos=QPointF(260, 0), title="Design")
        s_app = wc.add_step_node("approval", scene_pos=QPointF(540, 0), title="Approval")
        assert s_des is not None and s_app is not None
        wc.attach_files_to_step(s_des.node_id, [f1])
        # Mark step as Done -> template should reset step status cleanly to unlabeled
        m = s_des.meta()
        m["status"] = "done"
        s_des.set_meta(meta=m)
        store.update_workflow_node_meta(s_des.node_id, meta=m)

        wc._on_connection_dropped(s_des.node_id, "out", s_app.node_id, "in", "")
        e = next(iter(wc._edges_by_id.values()))
        store.update_workflow_edge_meta(e.edge_id, label="ready for review", note="Check bleed")
        e.set_meta("ready for review", "Check bleed")
        wc.create_group_from_nodes([s_des, s_app], "Review Stage")
        wc.add_sticky_note(scene_pos=QPointF(260, 140), title="Tip", note="Standard cover flow")
        app.processEvents()

        # 1. Save as template -> MUST strip ALL files and attached_files!
        tpl = store.save_workflow_as_template(wf1_id, "Cover Process")
        payload_json = tpl["template_json"]
        assert "secret_client_tag" not in payload_json
        assert '"file"' not in payload_json
        assert "attached_files" not in payload_json
        assert len(tpl["payload"]["nodes"]) == 3  # Design + Approval + Tip sticky
        assert len(tpl["payload"]["edges"]) == 1
        assert tpl["payload"]["edges"][0]["label"] == "ready for review"
        assert tpl["payload"]["edges"][0]["note"] == "Check bleed"
        assert len(tpl["payload"]["groups"]) == 1

        # 2. Create a second workflow from template -> fresh IDs, zero files, steps/arrows/labels/group intact
        wf2 = store.create_workflow_from_template(ws["id"], tpl["id"], "Winter Cover Flow")
        assert wf2 is not None
        wc.open_workflow_by_id(wf2["id"])
        app.processEvents()
        assert wc.wf_combo.count() == 2
        assert wc.wf_combo.itemData(0) == wf1_id  # original stays FIRST!
        assert win.windowTitle() == "Labelit - Workflow: Winter Cover Flow"
        assert wc.node_count() == 3
        assert wc.edge_count() == 1
        assert wc.group_count() == 1
        assert not any(hasattr(it, "file_path") for it in wc._nodes_by_id.values())
        edge2 = next(iter(wc._edges_by_id.values()))
        assert edge2.label == "ready for review"
        assert edge2.note == "Check bleed"

        # 3. Rename & Duplicate workflow
        assert store.rename_workflow(wf2["id"], "Winter Cover v2") is not None
        wc.open_workflow_by_id(wf2["id"])
        app.processEvents()
        assert win.windowTitle() == "Labelit - Workflow: Winter Cover v2"

        dup = wc.duplicate_current_workflow()
        assert dup is not None
        assert wc.wf_combo.count() == 3
        assert wc.node_count() == 3
        assert wc.edge_count() == 1

        # 4. Delete workflow with confirmation (Cancel keeps it; Confirm deletes + Undo restores everything!)
        monkeypatch.setattr("app.ui.workflow_canvas.ask_confirm", lambda *a, **kw: False)
        assert wc.delete_current_workflow_with_confirm() is False
        assert wc.wf_combo.count() == 3

        monkeypatch.setattr("app.ui.workflow_canvas.ask_confirm", lambda *a, **kw: True)
        deleted_id = wc.workflow_id()
        assert wc.delete_current_workflow_with_confirm() is True
        assert wc.wf_combo.count() == 2
        assert wc.can_undo_delete_workflow()

        restored = wc.undo_delete_workflow()
        assert restored is not None and restored["id"] == deleted_id
        assert wc.wf_combo.count() == 3
        assert wc.node_count() == 3

        # 5. Link workflow to Job and jump both ways (Workflow -> Job AND Job -> Workflow)
        store.set_workflow_job(wf2["id"], job["id"])
        wc.open_workflow_by_id(wf2["id"])
        app.processEvents()
        assert not wc.job_pill_btn.isHidden()
        assert wc.job_pill_btn.text() == "Launch Cover"

        # Click Job pill -> opens Job Board showing that exact Job!
        wc.job_pill_btn.click()
        app.processEvents()
        assert not win.is_workflow_active()
        assert win.center_stack.currentIndex() == 1
        assert win.job_board._group_id == job["id"]

        # Click Job Board "Workflow" button -> jumps straight back to the linked workflow!
        win.job_board.open_wf_btn.click()
        app.processEvents()
        assert win.is_workflow_active()
        assert wc.workflow_id() == wf2["id"]
        assert win.windowTitle() == "Labelit - Workflow: Winter Cover v2"

        # 6. Original file byte-for-byte untouched
        assert _sha256(f1) == orig_hash
    finally:
        win.close()
        app.processEvents()
        store.close()
