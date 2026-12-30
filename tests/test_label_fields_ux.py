"""Tests for self-explanatory label fields, remembered dropdowns, tag chips, and Edit Label Panel."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.label_editor_dialog import LabelEditorDialog
from app.ui.main_window import MainWindow


def test_fresh_db_label_field_defaults_and_help_texts(tmp_path: Path) -> None:
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    try:
        by_key = {f["field_key"]: f for f in store.list_label_fields(visible_only=False)}
        assert by_key["product"]["options"] == ["Notebook", "Catalog", "Calendar", "Journal"]
        assert by_key["design_type"]["options"] == ["Cover", "Banner", "Poster", "Logo"]
        assert by_key["production_type"]["options"] == ["Offset", "Dai", "Punch", "Sheet"]
        assert by_key["approval_status"]["options"] == [
            "Draft",
            "Sent",
            "Changes asked",
            "Approved",
            "Rejected",
        ]
        assert by_key["product"]["placeholder"] == "e.g. Notebook"
        assert by_key["design_type"]["placeholder"] == "e.g. Cover"
        assert by_key["production_type"]["placeholder"] == "e.g. Offset"
        assert by_key["approval_status"]["placeholder"] == "e.g. Draft"
        assert by_key["style_tags_raw"]["placeholder"] == "e.g. minimal, foil"
        for k in ("client_brand", "note", "product", "design_type", "production_type", "approval_status", "style_tags_raw"):
            assert len(by_key[k]["help_text"].strip()) >= 15
    finally:
        store.close()


def test_legacy_db_migration_preserves_custom_values_and_production_choices(tmp_path: Path) -> None:
    data_paths = ensure_data_layout(tmp_path / "appdata")
    db = data_paths["db_path"]

    # Create a legacy store, then downgrade label_field_defs to pre-v2 schema without placeholder/help_text
    s0 = DataStore(db, tmp_path)
    f = tmp_path / "old.cdr"
    f.write_bytes(b"old-cdr")
    rec = s0.get_or_register_file(f)
    s0.save_file_labels(
        rec["id"],
        status="done",
        product="Print",
        design_type="Photo collage",
        production_type="Screen Print",
        approval_status="Approved",
        style_tags_raw="retro, navy",
    )
    s0.close()

    conn = sqlite3.connect(str(db))
    conn.execute("DELETE FROM app_meta WHERE key = 'label_schema_v2_migrated'")
    conn.execute("DROP TABLE label_field_defs")
    conn.execute(
        "CREATE TABLE label_field_defs ("
        "field_key TEXT PRIMARY KEY, label TEXT NOT NULL, field_type TEXT NOT NULL, "
        "options_json TEXT NOT NULL DEFAULT '[]', sort_order INTEGER NOT NULL DEFAULT 0, "
        "visible INTEGER NOT NULL DEFAULT 1, is_builtin INTEGER NOT NULL DEFAULT 0, "
        "is_advanced INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)"
    )
    legacy_rows = [
        ("client_brand", "Client / Brand", "short_text", [], 0, 0),
        ("note", "Note", "long_text", [], 1, 0),
        ("product", "Product", "dropdown", ["notebook", "journal", "catalog", "calendar", "Print"], 2, 1),
        ("design_type", "Design Type", "dropdown", ["cover", "sticker", "Photo collage"], 3, 1),
        ("production_type", "Production", "dropdown", ["Foil", "Screen Print", "Dai"], 4, 1),
        ("approval_status", "Approval", "dropdown", ["draft", "in review", "approved", "VIP Hold"], 5, 1),
        ("style_tags_raw", "Style Tags", "tags", [], 6, 1),
    ]
    for k, lbl, ft, opts, ord_, adv in legacy_rows:
        conn.execute(
            "INSERT INTO label_field_defs(field_key, label, field_type, options_json, sort_order, visible, is_builtin, is_advanced, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 1, 1, ?, '2026-01-01')",
            (k, lbl, ft, json.dumps(opts), ord_, adv),
        )
    conn.commit()
    conn.close()

    store = DataStore(db, tmp_path)
    try:
        by_key = {f["field_key"]: f for f in store.list_label_fields(visible_only=False)}
        # Production keeps ALL existing values and adds missing Offset, Punch, Sheet (without duplicating Dai)
        prod_opts = by_key["production_type"]["options"]
        assert prod_opts == ["Foil", "Screen Print", "Dai", "Offset", "Punch", "Sheet"]

        # Product/Design Type/Approval use new defaults while keeping user custom values
        assert by_key["product"]["options"] == ["Notebook", "Catalog", "Calendar", "Journal", "Print"]
        assert by_key["design_type"]["options"] == ["Cover", "Banner", "Poster", "Logo", "Photo collage"]
        assert by_key["approval_status"]["options"] == ["Draft", "Sent", "Changes asked", "Approved", "Rejected", "VIP Hold"]

        # Saved file data is untouched
        saved = store.get_file_record(rec["id"])
        assert saved["product"] == "Print"
        assert saved["design_type"] == "Photo collage"
        assert saved["production_type"] == "Screen Print"
        assert saved["style_tags_raw"] == "retro, navy"

        # Migration runs only once — user removing an option afterwards sticks
        store.update_label_field("production_type", options=["Foil", "Laser Cut"])
    finally:
        store.close()

    store2 = DataStore(db, tmp_path)
    try:
        assert store2.get_label_field("production_type")["options"] == ["Foil", "Laser Cut"]
    finally:
        store2.close()


def test_remember_new_values_tag_chips_and_edit_label_panel_live(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "sample.cdr"
    f1.write_bytes(b"synth")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    rec = store.get_or_register_file(f1)
    store.save_file_labels(rec["id"], style_tags_raw="minimal, embossed")

    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()
    try:
        wi = win.workspace_inspector
        # Icons carry one-sentence explanations, fields carry example placeholders
        assert wi.product_combo.lineEdit().placeholderText() == "e.g. Notebook"
        assert wi.design_type_combo.lineEdit().placeholderText() == "e.g. Cover"
        assert wi.prod_type_combo.lineEdit().placeholderText() == "e.g. Offset"
        assert wi.approval_combo.lineEdit().placeholderText() == "e.g. Draft"
        assert wi.tags_edit.placeholderText() == "e.g. minimal, foil"
        assert "product" in wi.ico_product.toolTip().lower()

        # Mid-typing / debounced flush must NOT pollute dropdown options; explicit commit (Enter) MUST remember them
        wi.product_combo.setCurrentText("Ho")
        wi.flush_save()
        app.processEvents()
        assert "Ho" not in store.get_label_field("product")["options"]

        for combo, val in (
            (wi.product_combo, "Magazine"),
            (wi.design_type_combo, "Illustration"),
            (wi.prod_type_combo, "UV Print"),
            (wi.approval_combo, "On Hold"),
        ):
            combo.setCurrentText(val)
            combo.lineEdit().returnPressed.emit()
        wi.flush_save()
        app.processEvents()

        assert "Magazine" in store.get_label_field("product")["options"]
        assert "Illustration" in store.get_label_field("design_type")["options"]
        assert "UV Print" in store.get_label_field("production_type")["options"]
        assert "On Hold" in store.get_label_field("approval_status")["options"]

        # Clickable tag suggestion chip adds tag, selected chip removes it
        wi.refresh_tag_suggestions()
        app.processEvents()
        assert wi.tags_edit.add_tag("foil") is True
        assert "minimal" in wi.store.list_all_tags()
        assert "embossed" in wi.store.list_all_tags()
        wi.tags_edit.remove_tag("foil")
        assert wi.tags_edit.text() == ""

        # Edit Label Panel updates placeholder & explanation live
        dlg = LabelEditorDialog(store, parent=win)
        for i in range(dlg.fields_list.count()):
            if dlg.fields_list.item(i).data(256) == "product":  # Qt.ItemDataRole.UserRole == 256
                dlg.fields_list.setCurrentRow(i)
                break
        dlg.f_placeholder_edit.setText("e.g. Travel journal")
        dlg.f_help_edit.setText("Pick the main product type.")
        dlg._save_current_field()
        dlg.accept()
        wi.reload_field_schema(reload_current=True)
        win.inspector.reload_field_schema(reload_current=True)
        app.processEvents()

        assert wi.product_combo.lineEdit().placeholderText() == "e.g. Travel journal"
        assert wi.ico_product.toolTip() == "Pick the main product type."
        assert win.inspector.product_combo.lineEdit().placeholderText() == "e.g. Travel journal"

        # All fields remain optional — empty workspace saves cleanly
        ws2 = store.create_workspace("Empty Test", activate=True)
        wi.load_workspace(ws2["id"])
        wi.product_combo.setCurrentText("")
        wi.design_type_combo.setCurrentText("")
        wi.prod_type_combo.setCurrentText("")
        wi.approval_combo.setCurrentText("")
        wi.tags_edit.setText("")
        wi._dirty = True
        wi.flush_save()
        assert store.get_workspace(ws2["id"])["product"] == ""
    finally:
        win.close()
        app.processEvents()
        store.close()
