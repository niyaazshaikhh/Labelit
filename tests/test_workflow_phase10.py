"""Tests for Workflow Canvas Phase 10: PNG/PDF/prompt.md/labels.jsonl export, References & Resources modes, verify, non-overwrite, and 305+ item speed."""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.workflow_export import export_workflow_bundle
from app.ui.main_window import MainWindow
from app.ui.workflow_details import format_wf_ref_token


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_png(path: Path, color: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(96, 64, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


def test_workflow_phase10_references_resources_no_overwrite_and_verify(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    sub_a = lib / "brand_a"
    sub_b = lib / "brand_b"
    out_dir = tmp_path / "exports"
    lib.mkdir()

    # Deliberately create TWO files with the SAME filename in different subfolders to test collision safety!
    f_a = _make_png(sub_a / "cover.png", "#0078D4")
    f_b = _make_png(sub_b / "cover.png", "#73C991")
    f_att = lib / "die_guide.cdr"
    f_att.write_bytes(b"SYNTH_CDR_GUIDE_12345")
    hashes = {f_a: _sha256(f_a), f_b: _sha256(f_b), f_att: _sha256(f_att)}

    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "Summer Covers")
    job = store.create_group("Cover Review", kind="job")

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(out_dir),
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
        store.set_workflow_job(wc.workflow_id(), job["id"])

        s_des = wc.add_step_node("design", scene_pos=QPointF(0, 0), title="Design Start")
        wc.add_files([f_a, f_b], scene_pos=QPointF(260, -60))
        s_app = wc.add_step_node("approval", scene_pos=QPointF(540, 0), title="Approval Gate")
        s_sht = wc.add_step_node("sheet", scene_pos=QPointF(820, 0), title="Final Sheet")
        assert s_des and s_app and s_sht

        file_nodes = [n for n in wc._nodes_by_id.values() if hasattr(n, "file_path")]
        n_a = next(n for n in file_nodes if Path(n.file_path()) == f_a)
        n_b = next(n for n in file_nodes if Path(n.file_path()) == f_b)
        wc.attach_files_to_step(s_des.node_id, [f_att])
        wc.add_sticky_note(
            scene_pos=QPointF(260, 160),
            title="Production Tip",
            note=f"Verify margin with {format_wf_ref_token('node', s_app.node_id, 'Approval Gate')}.",
        )
        wc._on_connection_dropped(s_des.node_id, "out", n_a.node_id, "in", "")
        wc._on_connection_dropped(s_des.node_id, "out", n_b.node_id, "in", "")  # branch!
        wc._on_connection_dropped(n_a.node_id, "out", s_app.node_id, "in", "")
        wc._on_connection_dropped(n_b.node_id, "out", s_app.node_id, "in", "")
        wc._on_connection_dropped(s_app.node_id, "out", s_sht.node_id, "in", "")
        wc._on_connection_dropped(s_app.node_id, "out", s_des.node_id, "in", "")  # rework loop!

        for e in wc._edges_by_id.values():
            if e.target_node_id == s_des.node_id:
                store.update_workflow_edge_meta(e.edge_id, label="changes needed", note="Fix bleed")
                e.set_meta("changes needed", "Fix bleed")
            elif e.target_node_id == s_sht.node_id:
                store.update_workflow_edge_meta(e.edge_id, label="approved", note="Send to print")
                e.set_meta("approved", "Send to print")

        wc.create_group_from_nodes([n_a, n_b, s_app], "Review Stage")
        wc.flush_save()
        app.processEvents()

        fixed_dt = datetime(2026, 12, 29, 12, 0, 0)

        # 1. References mode export
        r_ref = export_workflow_bundle(
            store,
            wc.workflow_id(),
            out_dir,
            bundle_name="Summer Flow",
            include_resources=False,
            scene=wc.scene,
            content_rect=wc.scene.itemsBoundingRect(),
            now_dt=fixed_dt,
        )
        assert r_ref.verified_ok, f"Ref verify warnings: {r_ref.warnings}"
        assert r_ref.png_path and r_ref.png_path.stat().st_size > 1000
        assert r_ref.pdf_path and r_ref.pdf_path.stat().st_size > 1000
        assert r_ref.prompt_path and r_ref.jsonl_path
        assert r_ref.copied_files == 0
        assert not (r_ref.bundle_dir / "resources").exists()

        md_ref = r_ref.prompt_path.read_text(encoding="utf-8")
        assert "Design Start" in md_ref
        assert "Approval Gate" in md_ref
        assert "Final Sheet" in md_ref
        assert "Review Stage" in md_ref
        assert "Production Tip" in md_ref
        assert "@Approval Gate" in md_ref
        assert "Rework loop back to" in md_ref
        assert "changes needed" in md_ref
        assert "branch" in md_ref
        assert str(f_a) in md_ref

        jsonl_ref = [json.loads(line) for line in r_ref.jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        types = {r["record_type"] for r in jsonl_ref}
        assert {"workflow_meta", "workflow_group", "workflow_node", "workflow_edge", "workflow_summary"}.issubset(types)
        node_rows = [r for r in jsonl_ref if r["record_type"] == "workflow_node"]
        order_map = {r["title"]: r["process_order"] for r in node_rows}
        assert order_map["Design Start"] < order_map["Approval Gate"] < order_map["Final Sheet"]
        assert any(r["record_type"] == "workflow_edge" and r["is_rework"] for r in jsonl_ref)
        assert any(r["record_type"] == "workflow_edge" and r["is_branch"] for r in jsonl_ref)

        # 2. Resources mode export with SAME timestamp -> MUST NOT overwrite r_ref!
        r_res = export_workflow_bundle(
            store,
            wc.workflow_id(),
            out_dir,
            bundle_name="Summer Flow",
            include_resources=True,
            scene=wc.scene,
            content_rect=wc.scene.itemsBoundingRect(),
            now_dt=fixed_dt,
        )
        assert r_res.bundle_dir != r_ref.bundle_dir
        assert r_ref.bundle_dir.is_dir()
        assert r_res.verified_ok, f"Res verify failed: {r_res.warnings} / {r_res.leaked_original_paths}"
        assert r_res.leaked_original_paths == []
        assert r_res.copied_files == 3  # both same-named cover.png + die_guide.cdr kept separate!
        res_files = sorted(p.name for p in (r_res.bundle_dir / "resources").iterdir())
        assert len(res_files) == 3

        md_res = r_res.prompt_path.read_text(encoding="utf-8")
        jsonl_res_txt = r_res.jsonl_path.read_text(encoding="utf-8")
        pdf_res_raw = r_res.pdf_path.read_bytes().decode("latin-1", errors="ignore")
        for orig in (f_a, f_b, f_att):
            assert str(orig).lower() not in md_res.lower()
            assert str(orig).lower() not in jsonl_res_txt.lower()
            assert str(orig).lower() not in pdf_res_raw.lower()
        assert "resources/" in md_res
        assert "resources/" in jsonl_res_txt

        # Originals byte-for-byte untouched
        for p, h in hashes.items():
            assert _sha256(p) == h
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_workflow_phase10_speed_305_items(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    out_dir = tmp_path / "exports"
    lib.mkdir()
    paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    wf = store.get_or_create_default_workflow(ws["id"], name="Scale 305")

    # Seed 305 step/sticky nodes + 280 edges directly in SQLite (simulating a huge real production map)
    t_seed = time.monotonic()
    prev_ids: list[str] = []
    for lane in range(15):
        prev = ""
        for col in range(20):
            nd = store.add_workflow_node(
                wf["id"],
                node_kind="step",
                step_kind=("design", "dai", "punch", "approval", "sheet")[col % 5],
                title=f"L{lane}_S{col}",
                x=float(col * 280),
                y=float(lane * 120),
                width=216.0,
                height=78.0,
            )
            if prev:
                store.add_workflow_edge(wf["id"], prev, nd["id"], label=("approved" if col % 5 == 4 else ""))
            prev = nd["id"]
        if prev_ids:
            store.add_workflow_edge(wf["id"], prev, prev_ids[0], label="rework")
        prev_ids.append(prev)
    for i in range(5):
        store.add_workflow_node(wf["id"], node_kind="sticky", title=f"Note {i}", note="Large map check", x=float(i * 260), y=1950.0)
    assert len(store.list_workflow_nodes(wf["id"])) == 305

    from app.ui.workflow_canvas import WorkflowCanvasPane

    pane = WorkflowCanvasPane(store)
    pane.resize(1380, 820)
    t_load = time.monotonic()
    pane.open_workflow_by_id(wf["id"])
    load_ms = (time.monotonic() - t_load) * 1000.0
    assert pane.node_count() == 305
    assert load_ms < 10000.0, f"Loading 305 items too slow: {load_ms:.0f} ms"

    t_arr = time.monotonic()
    assert pane.auto_arrange() is True
    arr_ms = (time.monotonic() - t_arr) * 1000.0
    assert arr_ms < 6000.0, f"Auto-arrange 305 items too slow: {arr_ms:.0f} ms"

    t_exp = time.monotonic()
    res = export_workflow_bundle(
        store,
        wf["id"],
        out_dir,
        bundle_name="Scale 305",
        include_resources=False,
        scene=pane.scene,
        content_rect=pane.scene.itemsBoundingRect(),
    )
    exp_ms = (time.monotonic() - t_exp) * 1000.0
    print(f"305-ITEM TIMINGS: load={load_ms:.0f}ms, auto_arrange={arr_ms:.0f}ms, export={exp_ms:.0f}ms, png={res.png_path.stat().st_size}B, pdf={res.pdf_path.stat().st_size}B")
    assert res.verified_ok, res.warnings
    assert res.png_path.stat().st_size > 2000
    assert res.pdf_path.stat().st_size > 2000
    assert exp_ms < 15000.0, f"Exporting 305 items too slow: {exp_ms:.0f} ms"
    pane.close()
    store.close()
