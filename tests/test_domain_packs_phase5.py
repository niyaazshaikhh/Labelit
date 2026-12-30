"""Tests for Phase 5 Domain Profile & Schema Engine (Domain Packs)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.domain_packs import (
    DomainPack,
    auto_icon_for_field_label,
    get_domain_pack,
    load_all_packs,
    load_builtin_packs,
    render_domain_prompt_header,
    save_user_pack,
)
from app.ui.icons import ICONS_DIR
from app.ui.main_window import MainWindow


def test_builtin_domain_packs_valid_and_icons_exist() -> None:
    packs = load_builtin_packs(force_reload=True)
    expected_ids = {
        "graphic_packaging",
        "ui_ux_product",
        "software_qa",
        "photo_video",
        "research_docs",
        "general",
    }
    assert expected_ids.issubset(set(packs))

    available_svgs = {p.stem for p in ICONS_DIR.glob("*.svg")}
    for pack in packs.values():
        assert pack.icon in available_svgs, f"Pack {pack.id} icon {pack.icon!r} missing SVG"
        assert len(pack.default_fields) >= 5
        assert len(pack.workflow_steps) >= 3
        assert len(pack.element_tags) >= 4
        assert "{workspace_name}" in pack.prompt_template
        for fdef in pack.default_fields:
            icon = fdef.get("icon", "")
            if icon:
                assert icon in available_svgs, f"Field {fdef['field_key']} icon {icon!r} missing SVG"
        rendered = render_domain_prompt_header(pack, "Sprint 42")
        assert "Sprint 42" in rendered


def test_user_domain_pack_persistence_and_auto_icons(tmp_path: Path) -> None:
    user_dir = tmp_path / "domains"
    custom = DomainPack(
        id="medical_imaging",
        name="Medical Imaging",
        description="Scans, findings, and diagnostic review notes.",
        icon="file-image",
        default_fields=({"field_key": "client_brand", "label": "Study ID", "field_type": "short_text", "options": []},),
        workflow_steps=({"key": "intake", "label": "Intake"}, {"key": "reviewed", "label": "Reviewed"}),
        element_tags=("lesion", "artifact"),
        prompt_template="Role: Medical Review\nWorkspace: {workspace_name}",
        is_builtin=False,
    )
    saved = save_user_pack(custom, user_dir)
    assert saved.is_file()

    # Corrupt JSON file must be ignored gracefully without crashing
    (user_dir / "broken.json").write_text("{not-json", encoding="utf-8")

    all_packs = load_all_packs(user_dir=user_dir)
    assert any(p.id == "medical_imaging" and not p.is_builtin for p in all_packs)
    assert get_domain_pack("medical_imaging", user_dir=user_dir).name == "Medical Imaging"
    assert get_domain_pack("nonexistent_pack").id == "graphic_packaging"

    # Deterministic auto-icon inference for beginner-friendly field editing
    assert auto_icon_for_field_label("Client Name") == "briefcase"
    assert auto_icon_for_field_label("Bug Severity") == "file-code"
    assert auto_icon_for_field_label("Due Date") == "clock"
    assert auto_icon_for_field_label("Mystery", "number") == "hash"


def test_per_workspace_domain_switch_is_lossless(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "dom.sqlite", tmp_path)
    try:
        ws1 = st.get_active_workspace_id()
        ws2 = st.create_workspace("QA Triage", activate=False)["id"]

        # Default domain for existing workspace
        assert st.get_workspace_domain(ws1) == "graphic_packaging"

        # Save user values + custom field in ws1
        cf = st.add_custom_label_field("Batch Code", "short_text")
        st.save_workspace_labels(
            ws1,
            client_brand="Demo Studio",
            product="Notebook",
            note="Keep foil clear",
            custom_fields={cf["field_key"]: "BATCH-99"},
        )

        # Switch ws2 to software_qa and merge pack schema
        st.set_workspace_domain(ws2, "software_qa")
        qa_pack = get_domain_pack("software_qa")
        stats = st.apply_domain_pack(qa_pack.to_dict(), merge_only=True)
        assert stats["fields_updated"] >= 1
        assert stats["steps_added"] >= 1
        assert stats["elements_added"] >= 1

        # Per-workspace isolation: ws1 keeps graphic_packaging, ws2 is software_qa
        assert st.get_workspace_domain(ws1) == "graphic_packaging"
        assert st.get_workspace_domain(ws2) == "software_qa"

        # ZERO data loss in ws1 and custom field still exists
        ws1_after = st.get_workspace(ws1)
        assert ws1_after is not None
        assert ws1_after["client_brand"] == "Demo Studio"
        assert ws1_after["product"] == "Notebook"
        assert ws1_after["note"] == "Keep foil clear"
        assert ws1_after["custom_fields"][cf["field_key"]] == "BATCH-99"
        assert st.get_label_field(cf["field_key"]) is not None

        # Merged options keep both legacy & QA options
        prod_field = st.get_label_field("product")
        assert prod_field is not None
        assert "Notebook" in prod_field["options"]
        assert "Critical" in prod_field["options"]
    finally:
        st.close()


def test_main_window_domain_pack_selection_syncs_cleanly(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    win = MainWindow(cfg, paths, store)
    try:
        ws_id = win.workspace.active_workspace_id()
        win.workspace_inspector.domain_pack_selected.emit("ui_ux_product")
        app.processEvents()
        assert store.get_workspace_domain(ws_id) == "ui_ux_product"
        # Inspector label updated dynamically from the domain pack
        client_field = store.get_label_field("client_brand")
        assert client_field is not None and client_field["label"] == "Product / App"
    finally:
        win.close()
