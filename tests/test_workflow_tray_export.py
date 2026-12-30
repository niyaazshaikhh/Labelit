"""Tests for pinned Workflow card in Workspace tray, @Workflow notes, and LLM-readable export."""

from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import extract_ref_ids, format_ref_token, note_plain_display
from app.db.store import DataStore
from app.services.prompt_export import save_workspace_prompt_bundle_detailed
from app.ui.main_window import MainWindow


def _make_win(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    img = lib / "artwork.png"
    qimg = QImage(160, 120, QImage.Format.Format_ARGB32)
    qimg.fill(QColor("#2266AA"))
    assert qimg.save(str(img), "PNG")

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        view_mode="grid",
        first_run_guide_shown=True,
    )
    store = DataStore(dp["db_path"], lib)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 780)
    win.show()
    app.processEvents()
    return app, win, store, dp, img


def test_workflow_card_hidden_when_empty_and_first_when_populated(tmp_path: Path) -> None:
    app, win, store, dp, img = _make_win(tmp_path)
    try:
        ws = win.workspace
        ws_id = ws.active_workspace_id()

        # 1) Empty workflow (even if default board record exists) -> NO card, NO @Workflow, NO workflow.json
        wf = store.get_or_create_default_workflow(ws_id, "Main Flow")
        ws.refresh()
        app.processEvents()
        assert ws.workflow_card is None
        assert ws.drop_slot.isVisible() is True
        cands_empty = store.search_rich_reference_candidates("", workspace_id=ws_id)
        assert not any(c.get("ref_kind") == "workflow" for c in cands_empty)

        store.add_workspace_file(img, workspace_id=ws_id)
        out_empty = tmp_path / "out_empty"
        res_empty = save_workspace_prompt_bundle_detailed(
            store, dp["media_dir"], out_empty, workspace_id=ws_id, include_resources=False
        )
        assert res_empty.workflow_json_path is None
        assert not (res_empty.bundle_dir / "workflow.json").exists()
        assert "## Workflow" not in res_empty.prompt_path.read_text(encoding="utf-8")

        # 2) Add workflow nodes & edge -> Workflow card appears FIRST in Row 1
        n1, _created = store.add_workflow_file_node(wf["id"], img, x=0, y=0)
        n2 = store.add_workflow_node(
            wf["id"],
            node_kind="step",
            title="Approve Foil",
            note="Check 2mm bleed",
            step_kind="confirmed",
            x=280,
            y=0,
        )
        store.add_workflow_edge(wf["id"], n1["id"], n2["id"], label="sends to")
        ws.refresh()
        app.processEvents()

        assert ws.workflow_card is not None
        assert ws.cards_layout.itemAt(0).widget() is ws.workflow_card
        assert ws.drop_slot.isVisible() is False

        # Clicking the Workflow card opens the Workflow Canvas
        pt = QPointF(ws.workflow_card.rect().center())
        ws.workflow_card.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                pt,
                pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        app.processEvents()
        assert win.is_workflow_active() is True
        win.return_to_files()
        app.processEvents()
        assert win.is_workflow_active() is False

        # 3) @Workflow reference in Notes (pre-defined name "Workflow")
        wf_ref_id = f"wf:{ws_id}"
        cands = store.search_rich_reference_candidates("work", workspace_id=ws_id)
        assert cands and cands[0]["id"] == wf_ref_id
        assert cands[0]["name"] == "Workflow"
        assert cands[0]["ref_kind"] == "workflow"

        tok = format_ref_token(wf_ref_id, "Workflow")
        assert extract_ref_ids(f"Follow {tok} before export.") == [wf_ref_id]
        lookup = store.get_note_name_lookup([wf_ref_id])
        assert lookup[wf_ref_id] == "Workflow"
        assert note_plain_display(f"See {tok}", lookup) == "See @Workflow"
        assert win.workspace_inspector.note_edit._check_ref_status(wf_ref_id) == (True, "")

        # Jumping to @Workflow opens the Workflow Canvas
        win._jump_to_reference(wf_ref_id)
        app.processEvents()
        assert win.is_workflow_active() is True
        win.return_to_files()
        app.processEvents()

        # Save workspace note containing @Workflow
        store.save_workspace_labels(ws_id, note=f"See {tok} for production steps.")

        # 4) Export with References -> workflow.json + ## Workflow in prompt.md
        out_refs = tmp_path / "out_refs"
        res_refs = save_workspace_prompt_bundle_detailed(
            store, dp["media_dir"], out_refs, workspace_id=ws_id, include_resources=False
        )
        assert res_refs.workflow_json_path is not None
        assert res_refs.workflow_json_path.is_file()
        wf_data = json.loads(res_refs.workflow_json_path.read_text(encoding="utf-8"))
        assert wf_data["schema"] == "labelit.workflow/v1"
        wf_entry = wf_data["workflows"][0]
        assert len(wf_entry["nodes"]) == 2
        assert len(wf_entry["edges"]) == 1
        assert "position" not in wf_entry["nodes"][0]
        assert "groups" not in wf_entry
        assert wf_entry["edges"][0]["from_label"] == "artwork.png"
        assert wf_entry["edges"][0]["to_label"] == "Approve Foil"
        assert wf_entry["edges"][0]["label"] == "sends to"

        md_refs = res_refs.prompt_path.read_text(encoding="utf-8")
        assert "## Workflow (`workflow.json`)" in md_refs
        assert "Approve Foil" in md_refs
        assert "artwork.png --[sends to]--> Approve Foil" in md_refs
        assert "`Workflow` (`workflow.json`)" in md_refs
        # No redundant echo of artwork.png under "Referenced items:" or "Relative path:"
        assert "Referenced items:" not in md_refs
        assert "Relative path:" not in md_refs

        # 5) Export with Resources -> portable relative path only (zero absolute source path leak!)
        out_res = tmp_path / "out_res"
        res_portable = save_workspace_prompt_bundle_detailed(
            store, dp["media_dir"], out_res, workspace_id=ws_id, include_resources=True
        )
        assert res_portable.workflow_json_path is not None
        wf_json_txt = res_portable.workflow_json_path.read_text(encoding="utf-8")
        assert str(img) not in wf_json_txt
        assert "resources/" in wf_json_txt

        # 6) Delete all nodes -> Workflow card hides again
        store.delete_workflow_node(n1["id"])
        store.delete_workflow_node(n2["id"])
        ws.refresh()
        app.processEvents()
        assert ws.workflow_card is None
    finally:
        win.close()
        app.processEvents()
        store.close()
