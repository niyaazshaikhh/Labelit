"""Phase 4 tests: report.pdf, labels.jsonl (v0.2), Save Prompt checkboxes, portability, and verifier."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.config import ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.services.bundle_export import build_report_html_and_resources, verify_export_bundle
from app.services.prompt_export import (
    collect_workspace_prompt_plan,
    save_workspace_prompt_bundle_detailed,
)
from app.ui.save_prompt_dialog import SavePromptDialog


def _make_png_bytes(tmp_path: Path, name: str = "shot.png", bg: str = "#ECEFF4") -> bytes:
    img = QImage(320, 200, QImage.Format.Format_ARGB32)
    img.fill(QColor(bg))
    p = QPainter(img)
    p.setPen(QColor("#111111"))
    p.drawRect(30, 30, 260, 140)
    p.end()
    out = tmp_path / name
    assert img.save(str(out), "PNG")
    return out.read_bytes()


def _seed_workspace(tmp_path: Path):
    lib = tmp_path / "SynthLib"
    (lib / "ClientA").mkdir(parents=True)
    (lib / "ClientB").mkdir(parents=True)
    (lib / "Refs").mkdir(parents=True)

    f_front = lib / "ClientA" / "cover.cdr"
    f_dup = lib / "ClientB" / "cover.cdr"
    f_ref = lib / "Refs" / "archive_ref.cdr"
    f_front.write_bytes(b"FRONT-CONTENT-AAA")
    f_dup.write_bytes(b"DUP-CONTENT-BBB")
    f_ref.write_bytes(b"REF-CONTENT-CCC")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], lib)
    fdef = store.add_custom_label_field("GSM Weight", "number")
    gsm_key = fdef["field_key"]

    r_front = store.get_or_register_file(f_front, compute_hash=True)
    r_dup = store.get_or_register_file(f_dup, compute_hash=True)
    r_ref = store.get_or_register_file(f_ref, compute_hash=True)

    store.save_file_labels(
        r_front["id"],
        status="done",
        client_brand="Apex Synth",
        product="notebook",
        note=f"Match colour from {format_ref_token(r_ref['id'], 'archive_ref.cdr')}",
        custom_fields={gsm_key: 350},
    )
    store.add_link("file", r_front["id"], "file", r_dup["id"], "same_job", note="Pair set")

    job = store.create_group("Summer Cover Job", kind="job", client_brand="Apex Synth", note="Main job brief")
    store.add_files_to_group(job["id"], [f_front, f_dup])
    store.set_group_item_step(job["id"], r_front["id"], "design")
    store.set_group_item_step(job["id"], r_dup["id"], "dai")

    ws_id = store.get_active_workspace_id()
    store.add_workspace_file(f_front, workspace_id=ws_id)
    store.add_workspace_file(f_dup, workspace_id=ws_id)
    shot = store.add_workspace_screenshot(
        data_paths["media_dir"],
        _make_png_bytes(tmp_path),
        title="Foil Check",
        note="Inspect border clearance.",
        width_px=320,
        height_px=200,
        workspace_id=ws_id,
    )
    store.replace_image_state(
        "screenshot",
        shot["item_id"],
        [
            {
                "id": "ann-1",
                "kind": "rect",
                "element_type": "foil area",
                "number_index": 1,
                "geometry": {"x1": 40, "y1": 50, "x2": 180, "y2": 130},
                "style": {"color": "#E63946", "width": 3},
                "text_content": "",
                "note": "Gold foil border",
            }
        ],
        None,
    )
    store.save_workspace_labels(
        ws_id,
        name="Summer Cover WS",
        status="in_progress",
        client_brand="Apex Synth",
        note=f"Workspace brief mentioning {format_ref_token(r_front['id'], 'cover.cdr')} and {format_ref_token(shot['item_id'], 'Foil Check')}.",
        custom_fields={gsm_key: 350},
    )
    return store, data_paths, lib, ws_id, gsm_key, (f_front, f_dup, f_ref), (r_front, r_dup, r_ref), shot


def test_phase4_references_mode_pdf_jsonl_and_verify(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    store, data_paths, _lib, ws_id, gsm_key, _files, (r_front, _r_dup, r_ref), shot = _seed_workspace(tmp_path)
    out_dir = tmp_path / "output"
    try:
        res = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            out_dir,
            workspace_id=ws_id,
            bundle_name="phase4-refs",
            include_resources=False,
            include_report_pdf=True,
            include_labels_jsonl=True,
            now_dt=datetime(2026, 12, 28, 20, 30, 0),
        )
        assert res.prompt_path.is_file()
        assert res.report_path is not None and res.report_path.is_file()
        assert res.report_path.read_bytes()[:5] == b"%PDF-"
        assert res.jsonl_path is not None and res.jsonl_path.is_file()
        assert res.verification["ok"] is True

        # Parse JSONL and confirm every Phase 4 record type & relationship
        recs = [json.loads(line) for line in res.jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        by_type: dict[str, list[dict]] = {}
        for r in recs:
            by_type.setdefault(r["record_type"], []).append(r)

        assert by_type["bundle_meta"][0]["schema_version"] == "0.2"
        assert by_type["bundle_meta"][0]["mode"] == "references"
        ws_rec = by_type["workspace"][0]
        assert ws_rec["labels"]["custom_fields"][gsm_key] == 350
        assert len(ws_rec["note_mentions"]) == 2
        assert len(by_type["job"]) == 1
        assert len(by_type["job"][0]["members"]) == 2
        assert len(by_type["file"]) == 2
        f_front_rec = next(f for f in by_type["file"] if f["id"] == r_front["id"])
        assert f_front_rec["labels"]["custom_fields"][gsm_key] == 350
        assert f_front_rec["abs_path_at_export"].endswith("cover.cdr")
        assert len(by_type["screenshot"]) == 1
        assert by_type["screenshot"][0]["clean_image"].startswith("images/")
        assert by_type["screenshot"][0]["annotated_image"].startswith("images/")
        assert len(by_type["annotation"]) == 1
        assert by_type["annotation"][0]["element_type"] == "foil area"
        assert by_type["annotation"][0]["number_index"] == 1
        link_types = {l["link_type"] for l in by_type["link"]}
        assert "same_job" in link_types
        assert "note_mention" in link_types
        assert any(l["target_id"] == r_ref["id"] and l["link_type"] == "note_mention" for l in by_type["link"])
        assert any(l["target_id"] == shot["item_id"] and l["link_type"] == "note_mention" for l in by_type["link"])

        # Re-saving never overwrites the earlier bundle folder
        res2 = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            out_dir,
            workspace_id=ws_id,
            bundle_name="phase4-refs",
            include_resources=False,
            now_dt=datetime(2026, 12, 28, 20, 30, 0),
        )
        assert res2.bundle_dir != res.bundle_dir
        assert res.bundle_dir.is_dir() and res2.bundle_dir.is_dir()
    finally:
        store.close()


def test_phase4_resources_mode_relative_only_and_movable(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    store, data_paths, lib, ws_id, _gsm_key, (f_front, f_dup, f_ref), _recs, _shot = _seed_workspace(tmp_path)
    out_dir = tmp_path / "output"
    try:
        res = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            out_dir,
            workspace_id=ws_id,
            bundle_name="phase4-portable",
            include_resources=True,
            include_report_pdf=True,
            include_labels_jsonl=True,
            now_dt=datetime(2026, 12, 28, 20, 35, 0),
        )
        assert res.verification["ok"] is True
        assert len(res.copied_files) == 3  # f_front, f_dup (separated!), and @-referenced f_ref
        assert res.duplicate_names  # cover.cdr separated

        # ZERO original absolute paths in prompt.md, labels.jsonl, OR report HTML!
        md_txt = res.prompt_path.read_text(encoding="utf-8")
        jsonl_txt = res.jsonl_path.read_text(encoding="utf-8")
        for p in (f_front, f_dup, f_ref):
            for variant in (str(p), str(p).replace("\\", "/")):
                assert variant not in md_txt
                assert variant not in jsonl_txt
        assert str(lib) not in jsonl_txt
        assert str(lib).replace("\\", "/") not in jsonl_txt

        # Verify PDF HTML source also has zero original paths
        plan = collect_workspace_prompt_plan(store, data_paths["media_dir"], workspace_id=ws_id)
        html_txt, _imgs = build_report_html_and_resources(
            plan,
            res.bundle_dir,
            bundle_name="phase4-portable",
            include_resources=True,
            copied_file_rel={c["id"]: c["rel_path"] for c in res.copied_files},
            shot_entries=[],
            shot_rel_map={},
            file_mark_exports={},
        )
        for p in (f_front, f_dup, f_ref):
            assert str(p) not in html_txt
            assert str(p).replace("\\", "/") not in html_txt

        # Move entire folder elsewhere and re-verify
        moved_dir = tmp_path / "elsewhere" / "moved_bundle"
        moved_dir.parent.mkdir(parents=True)
        shutil.move(str(res.bundle_dir), str(moved_dir))
        ver = verify_export_bundle(
            moved_dir,
            include_resources=True,
            include_report_pdf=True,
            include_labels_jsonl=True,
            copied_files=res.copied_files,
            shot_entries=[],
            file_mark_exports={},
            missing_files=[],
            missing_screenshots=[],
            forbidden_abs_paths=[str(f_front), str(f_dup), str(f_ref)],
        )
        assert ver["ok"] is True

        # Corrupting a copied file is caught by verification
        corrupt_target = moved_dir / Path(*res.copied_files[0]["rel_path"].split("/"))
        corrupt_target.write_bytes(b"TAMPERED")
        bad_ver = verify_export_bundle(
            moved_dir,
            include_resources=True,
            include_report_pdf=True,
            include_labels_jsonl=True,
            copied_files=res.copied_files,
            shot_entries=[],
            file_mark_exports={},
            missing_files=[],
            missing_screenshots=[],
        )
        assert bad_ver["ok"] is False
        assert bad_ver["errors"]

        # Verify report.pdf path-leak check actively catches leaked original absolute paths
        from app.services.bundle_export import render_report_pdf

        leaked_pdf = moved_dir / "report.pdf"
        leaked_html = f"<html><body><p>Original path leaked: {f_front}</p></body></html>"
        render_report_pdf(leaked_pdf, leaked_html, {})
        leak_ver = verify_export_bundle(
            moved_dir,
            include_resources=True,
            include_report_pdf=True,
            include_labels_jsonl=True,
            copied_files=res.copied_files,
            shot_entries=[],
            file_mark_exports={},
            missing_files=[],
            missing_screenshots=[],
            forbidden_abs_paths=[str(f_front), str(f_dup), str(f_ref)],
            report_html_text=leaked_html if _app.platformName() == "offscreen" else None,
        )
        assert leak_ver["ok"] is False
        assert any("report.pdf" in e and "leaked" in e for e in leak_ver["errors"])
    finally:
        store.close()


def test_phase4_checkboxes_and_optional_outputs(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    store, data_paths, _lib, ws_id, _gsm_key, _files, _recs, _shot = _seed_workspace(tmp_path)
    out_dir = tmp_path / "output"
    try:
        plan = collect_workspace_prompt_plan(store, data_paths["media_dir"], workspace_id=ws_id)
        dlg = SavePromptDialog(plan, "Summer Cover WS", str(out_dir))
        assert dlg.chk_report_pdf.isChecked() is True
        assert dlg.chk_labels_jsonl.isChecked() is True
        assert dlg.include_report_pdf() is True
        assert dlg.include_labels_jsonl() is True
        dlg.chk_report_pdf.setChecked(False)
        dlg.chk_labels_jsonl.setChecked(False)
        assert dlg.include_report_pdf() is False
        assert dlg.include_labels_jsonl() is False
        dlg.close()

        # Exporting with both unchecked writes prompt.md only (plus images/)
        res = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            out_dir,
            workspace_id=ws_id,
            bundle_name="md-only",
            include_resources=False,
            include_report_pdf=False,
            include_labels_jsonl=False,
            now_dt=datetime(2026, 12, 28, 20, 40, 0),
        )
        assert res.prompt_path.is_file()
        assert res.report_path is None and not (res.bundle_dir / "report.pdf").exists()
        assert res.jsonl_path is None and not (res.bundle_dir / "labels.jsonl").exists()
        assert res.verification["ok"] is True
    finally:
        store.close()


def test_phase4_pdf_long_notes_large_image_many_marks_paginate_cleanly(tmp_path: Path) -> None:
    from PySide6.QtPdf import QPdfDocument

    _app = QApplication.instance() or QApplication([])
    store, data_paths, _lib, ws_id, _gsm_key, _files, _recs, shot = _seed_workspace(tmp_path)
    try:
        long_note = "\n".join(f"Long workspace line {i:02d}: keep bleed & foil spacing." for i in range(1, 32))
        store.save_workspace_labels(ws_id, name="Pagination Check", note=long_note)
        marks = [
            {
                "id": f"mk-{i}",
                "kind": "rect",
                "element_type": "foil area",
                "number_index": i,
                "geometry": {"x": 20 + (i % 4) * 50, "y": 20 + (i // 4) * 20, "w": 40, "h": 15},
                "style": {"color": "#E63946", "width": 2},
                "text_content": "",
                "note": f"Legend note #{i:02d} checking page wrap.",
            }
            for i in range(1, 25)
        ]
        store.replace_image_state("screenshot", shot["item_id"], marks, None)
        res = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            tmp_path / "output",
            workspace_id=ws_id,
            bundle_name="paginate-check",
            include_resources=True,
            include_report_pdf=True,
            include_labels_jsonl=True,
            now_dt=datetime(2026, 12, 28, 20, 45, 0),
        )
        assert res.verification["ok"] is True
        assert res.report_path is not None

        doc = QPdfDocument()
        assert doc.load(str(res.report_path)) == QPdfDocument.Error.None_
        assert doc.pageCount() >= 3
        all_txt = "\n".join(doc.getAllText(pi).text() for pi in range(doc.pageCount()))
        doc.close()

        # Under Qt's offscreen platform plugin, QPdfWriter omits /ToUnicode CMaps so text extraction is empty.
        if _app.platformName() != "offscreen":
            assert "Long workspace line 01" in all_txt
            assert "Long workspace line 31" in all_txt
            assert "Marks (continued)" in all_txt
            for i in (1, 10, 11, 24):
                assert f"Legend note #{i:02d}" in all_txt
    finally:
        store.close()
