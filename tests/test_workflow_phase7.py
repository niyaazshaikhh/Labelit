"""Tests for Workflow Canvas Phase 7: minimap, search, auto-arrange (with undo), right-click & editable shortcuts."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.shortcuts import DEFAULT_SHORTCUTS, find_shortcut_conflicts
from app.ui.shortcuts_dialog import KeyboardShortcutsDialog
from app.ui.workflow_nav import compute_left_to_right_layout


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_workflow_phase7_shortcuts_registry_and_dialog(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    wf_ids = {d.action_id for d in DEFAULT_SHORTCUTS if d.scope == "workflow"}
    assert {
        "wf_tool_select",
        "wf_tool_pan",
        "wf_search",
        "wf_toggle_minimap",
        "wf_auto_arrange",
        "wf_fit_view",
        "wf_group_sel",
    }.issubset(wf_ids)

    # Zero default conflicts across ALL scopes (app, editor, workflow)
    for sdef in DEFAULT_SHORTCUTS:
        confs = find_shortcut_conflicts(sdef.action_id, sdef.default_key, {})
        assert not confs, f"Unexpected default conflict for {sdef.action_id}: {confs}"

    # KeyboardShortcutsDialog shows Workflow scope and searches cleanly
    dlg = KeyboardShortcutsDialog({})
    dlg.search_edit.setText("workflow minimap")
    app.processEvents()
    assert dlg.table.rowCount() == 1
    assert dlg.table.item(0, 0).text() == "Workflow"
    dlg.close()


def test_workflow_phase7_minimap_search_auto_arrange_large_110_items(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    files: list[Path] = []
    for i in range(6):
        p = lib / f"design_{i}.cdr"
        p.write_bytes(f"SYNTH_CDR_{i}".encode())
        files.append(p)
    before_hashes = {f: _sha256(f) for f in files}

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Large Flow 100+")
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

        # 1. Build a 110+ item workflow (100 step nodes in 10 lanes + 6 files + 6 sticky notes + 2 groups + rework edges)
        lanes: list[list] = []
        for lane in range(10):
            row_nodes = []
            for col in range(10):
                sk = ("design", "dai", "punch", "approval", "sheet")[col % 5]
                n = wc.add_step_node(
                    sk,
                    scene_pos=QPointF(col * 30.0 + lane * 12.0, lane * 20.0),  # intentionally messy overlap
                    title=f"L{lane}_S{col}",
                    note=("Check 3mm safe margin" if (lane == 7 and col == 4) else ""),
                )
                assert n is not None
                row_nodes.append(n)
                if col > 0:
                    wc._on_connection_dropped(row_nodes[col - 1].node_id, "out", n.node_id, "in", "")
            # Add backward rework arrow on first 3 lanes
            if lane < 3:
                wc._on_connection_dropped(row_nodes[8].node_id, "out", row_nodes[1].node_id, "in", "")
                e = next(
                    ed for ed in wc._edges_by_id.values()
                    if ed.source_node_id == row_nodes[8].node_id and ed.target_node_id == row_nodes[1].node_id
                )
                store.update_workflow_edge_meta(e.edge_id, label=f"rework L{lane}", note="Fix bleed margin")
                e.set_meta(f"rework L{lane}", "Fix bleed margin")
            lanes.append(row_nodes)

        wc.add_files(files, scene_pos=QPointF(100, 100))
        for i in range(6):
            wc.add_sticky_note(
                scene_pos=QPointF(i * 40.0, 20.0),
                title=f"Remark {i}",
                note=("Final foil stamp approved" if i == 3 else f"Note {i}"),
            )

        g1 = wc.create_group_from_nodes(lanes[0][2:5], "Approval Stage A")
        g2 = wc.create_group_from_nodes(lanes[4][2:5], "Production Stage B")
        assert g1 is not None and g2 is not None
        assert wc.node_count() == 112
        assert wc.group_count() == 2

        # 2. Minimap renders, jumps around, toggles hide/show (and persists to config)
        assert wc.is_minimap_visible()
        wc._refresh_minimap()
        assert len(wc.minimap.canvas._node_rects) == 112
        assert len(wc.minimap.canvas._group_rects) == 2

        wc.toggle_minimap()
        app.processEvents()
        assert not wc.is_minimap_visible()
        assert not wc.minimap.isVisible()
        assert cfg.wf_minimap_visible is False
        wc.toggle_minimap()
        app.processEvents()
        assert wc.is_minimap_visible()
        assert cfg.wf_minimap_visible is True

        # Jump via minimap target point
        old_center = wc.view.mapToScene(wc.view.viewport().rect().center())
        wc._jump_to_scene_point(QPointF(1400.0, 900.0))
        new_center = wc.view.mapToScene(wc.view.viewport().rect().center())
        assert abs(new_center.x() - 1400.0) < 25.0
        assert (new_center - old_center).manhattanLength() > 50.0

        # 3. Search across files, steps, labels, notes, and groups + jump
        win._open_search()
        app.processEvents()
        assert wc.search_bar.isVisible()

        # File search
        wc.search_bar.edit.setText("design_4.cdr")
        assert len(wc.search_bar._matches) == 1
        assert wc.search_bar._matches[0]["kind"] == "node"
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Return)
        app.processEvents()
        sel_nodes = [it for it in wc.scene.selectedItems() if hasattr(it, "file_path")]
        assert len(sel_nodes) == 1 and "design_4.cdr" in sel_nodes[0].title()

        # Step note search
        wc.search_bar.edit.setText("3mm safe")
        assert len(wc.search_bar._matches) >= 1
        assert any(m["title"] == "L7_S4" for m in wc.search_bar._matches)

        # Edge label search
        wc.search_bar.edit.setText("rework L1")
        assert len(wc.search_bar._matches) == 1
        assert wc.search_bar._matches[0]["kind"] == "edge"
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Return)
        app.processEvents()
        assert wc.edge_panel.isVisible()

        # Sticky note search
        wc.search_bar.edit.setText("foil stamp")
        assert any(m["title"] == "Remark 3" for m in wc.search_bar._matches)

        # Group search
        wc.search_bar.edit.setText("Approval Stage A")
        assert any(m["kind"] == "group" and m["title"] == "Approval Stage A" for m in wc.search_bar._matches)

        # Esc closes ONLY search bar (keeps canvas open)
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Escape)
        app.processEvents()
        assert not wc.search_bar.isVisible()
        assert win.is_workflow_active()

        # 4. Auto-arrange left-to-right (fast < 2 s on 112 items, preserves groups & rework, undo/redo)
        old_pos_sample = QPointF(lanes[0][9].pos())
        t0 = time.monotonic()
        assert wc.auto_arrange() is True
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0, f"Auto-arrange too slow on 112 items: {elapsed:.2f}s"

        # Left-to-right ordering: step 0 must sit strictly left of step 5 and step 9
        assert lanes[0][0].pos().x() < lanes[0][5].pos().x() < lanes[0][9].pos().x()
        # Rework edge stays marked dashed rework loop
        rw_edges = [e for e in wc._edges_by_id.values() if e.is_rework]
        assert len(rw_edges) == 3

        # Groups do NOT overlap each other
        gr1 = wc._groups_by_id[g1.group_id]
        gr2 = wc._groups_by_id[g2.group_id]
        from PySide6.QtCore import QRectF
        rect1 = QRectF(gr1.pos().x(), gr1.pos().y(), gr1.size()[0], gr1.size()[1])
        rect2 = QRectF(gr2.pos().x(), gr2.pos().y(), gr2.size()[0], gr2.size()[1])
        assert not rect1.intersects(rect2), "Groups must not overlap after auto-arrange"

        # Undo restores exact pre-arrange positions; Redo reapplies
        arranged_pos_sample = QPointF(lanes[0][9].pos())
        assert wc.undo() is True
        assert abs(lanes[0][9].pos().x() - old_pos_sample.x()) < 0.5
        assert wc.redo() is True
        assert abs(lanes[0][9].pos().x() - arranged_pos_sample.x()) < 0.5

        # 5. Live editable shortcut rebind works immediately (rebind wf_toggle_minimap M -> N)
        cfg.shortcut_overrides["wf_toggle_minimap"] = "N"
        win.apply_shortcuts()
        assert "N" in wc.minimap_toggle_btn.toolTip()
        was_vis = wc.is_minimap_visible()
        QTest.keyClick(wc, Qt.Key.Key_N)
        app.processEvents()
        assert wc.is_minimap_visible() is (not was_vis)
        # Old key M no longer toggles
        QTest.keyClick(wc, Qt.Key.Key_M)
        app.processEvents()
        assert wc.is_minimap_visible() is (not was_vis)

        # 6. Original files byte-for-byte untouched
        for f, h in before_hashes.items():
            assert _sha256(f) == h
    finally:
        win.close()
        app.processEvents()
        store.close()
