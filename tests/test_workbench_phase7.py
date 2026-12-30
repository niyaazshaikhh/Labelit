"""Tests for Phase 7 Domain-Agnostic Labeling & Annotation Workbench."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.labeling_workbench import (
    LabelPreset,
    default_presets_for_domain,
    load_label_presets,
    make_pdf_annotation,
    make_text_span_annotation,
    make_timestamp_annotation,
    save_label_presets,
)
from app.ui.main_window import MainWindow


def test_annotation_spans_formatting_and_db_crud(tmp_path: Path) -> None:
    pdf_s = make_pdf_annotation(3, label="Margin bleed", tag="layout", note="Check crop box")
    txt_s = make_text_span_annotation(12, 28, label="Race condition", tag="bug", note="Lock missing")
    med_s = make_timestamp_annotation(84_000, 105_000, label="Audio pop", tag="audio", note="De-click")

    assert pdf_s.formatted_anchor() == "p.3"
    assert txt_s.formatted_anchor() == "L12–L28"
    assert med_s.formatted_anchor() == "01:24–01:45"
    assert "[p.3] #layout Margin bleed — Check crop box" == pdf_s.to_llm_line()
    assert "[L12–L28] #bug Race condition — Lock missing" == txt_s.to_llm_line()
    assert "[01:24–01:45] #audio Audio pop — De-click" == med_s.to_llm_line()

    st = DataStore(tmp_path / "ann.sqlite", tmp_path)
    try:
        f = tmp_path / "spec.pdf"
        f.write_bytes(b"%PDF-1.4")
        rec = st.get_or_register_file(f)

        r1 = st.add_file_annotation(rec["id"], pdf_s.kind, pdf_s.anchor, label=pdf_s.label, tag=pdf_s.tag, note=pdf_s.note)
        r2 = st.add_file_annotation(rec["id"], txt_s.kind, txt_s.anchor, label=txt_s.label)
        assert len(st.list_file_annotations(rec["id"])) == 2
        assert len(st.list_file_annotations(rec["id"], kind="pdf_page")) == 1
        assert st.list_file_annotations(rec["id"], kind="pdf_page")[0]["anchor"] == {"page": 3}

        assert st.delete_file_annotation(r1["id"]) is True
        assert st.delete_file_annotation(r1["id"]) is False
        assert len(st.list_file_annotations(rec["id"])) == 1
        assert st.list_file_annotations(rec["id"])[0]["id"] == r2["id"]
    finally:
        st.close()


def test_label_presets_persistence_and_domain_defaults(tmp_path: Path) -> None:
    p_file = tmp_path / "label_presets.json"
    qa_defaults = load_label_presets(p_file, domain_id="software_qa")
    assert qa_defaults[1].name == "Critical Bug"
    assert "critical" in qa_defaults[1].tags

    custom = [
        LabelPreset(1, "Hero Shot", status="done", tags=("hero", "keep"), fields={"approval_status": "Hero"}),
        LabelPreset(2, "Recut", status="in_progress", tags=("recut",)),
    ]
    save_label_presets(custom, p_file)
    loaded = load_label_presets(p_file)
    assert set(loaded) == {1, 2}
    assert loaded[1].name == "Hero Shot"
    assert loaded[1].tags == ("hero", "keep")
    assert default_presets_for_domain("ui_ux_product")[2].status == "done"


def test_main_window_preset_stamp_and_review_mode_advance(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "a_first.png"
    f2 = lib / "b_second.png"
    f1.write_bytes(b"\x89PNG\r\n\x1a\n")
    f2.write_bytes(b"\x89PNG\r\n\x1a\n")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        view_mode="list",
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    win = MainWindow(cfg, paths, store)
    try:
        win.explorer.wait_for_load(2500)
        app.processEvents()
        win.explorer.select_file_path(f1)
        app.processEvents()

        # Enable Keyboard-First Review Mode
        assert win.toggle_review_mode(True) is True
        # Apply Preset 3 ("Approved": done + tag "approved")
        assert win.apply_label_preset(3) is True
        app.processEvents()

        r1 = store.get_file_by_path(f1)
        assert r1 is not None
        assert r1["status"] == "done"
        assert "approved" in (r1.get("style_tags_raw") or "").lower()

        # Review Mode auto-advanced to f2
        sel_after = win.explorer.selected_file_paths()
        assert sel_after and sel_after[0].name == "b_second.png"

        # Applying preset without selection falls back cleanly to active workspace
        win.explorer.clear_selection()
        assert win.apply_label_preset(1) is True
        ws = store.get_workspace(win.workspace.active_workspace_id())
        assert ws is not None and ws["status"] == "in_progress"
    finally:
        win.close()
