"""Tests for Edit > Edit Label Panel (Part 3): custom fields, lists, search, prompt, backup, reset."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.backup import create_backup, restore_backup
from app.services.prompt_export import save_workspace_prompt_bundle
from app.ui.label_editor_dialog import LabelEditorDialog
from app.ui.main_window import MainWindow


def test_custom_fields_all_types_rename_keeps_data_search_prompt_backup_reset(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    sample = lib / "gold_cover.cdr"
    sample.write_bytes(b"synthetic-tag")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], lib)
    rec = store.get_or_register_file(sample)

    # Add custom fields across all 8 types
    f_short = store.add_custom_label_field("GSM Weight", "short_text")
    f_long = store.add_custom_label_field("Print Notes", "long_text")
    f_drop = store.add_custom_label_field("Paper Stock", "dropdown", options=["Art Card", "Kraft"])
    f_multi = store.add_custom_label_field("Finishes", "multi_select", options=["Foil", "Emboss", "UV"])
    f_chk = store.add_custom_label_field("Double Sided", "checkbox")
    f_num = store.add_custom_label_field("Order Qty", "number")
    f_date = store.add_custom_label_field("Due Date", "date")
    f_tags = store.add_custom_label_field("Mood Tags", "tags")

    custom_vals = {
        f_short["field_key"]: "350gsm",
        f_long["field_key"]: "Use metallic ink on back",
        f_drop["field_key"]: "Kraft",
        f_multi["field_key"]: ["Foil", "Emboss"],
        f_chk["field_key"]: True,
        f_num["field_key"]: 5000,
        f_date["field_key"]: "2027-01-15",
        f_tags["field_key"]: "luxury, textured",
    }
    store.save_file_labels(
        rec["id"],
        status="done",
        client_brand="Apex",
        note="Keep margins tight",
        custom_fields=custom_vals,
    )

    # Usage count detects used fields accurately
    assert store.count_label_field_usage(f_short["field_key"]) == 1
    assert store.count_label_field_usage("client_brand") == 1

    # Rename label keeps field_key and ALL saved data intact!
    store.update_label_field(f_drop["field_key"], label="Card Material")
    store.update_label_field("client_brand", label="Customer")
    assert store.get_file_record(rec["id"])["custom_fields"][f_drop["field_key"]] == "Kraft"
    assert store.get_file_record(rec["id"])["client_brand"] == "Apex"

    # Reorder & hide
    all_keys = [f["field_key"] for f in store.list_label_fields()]
    all_keys.reverse()
    store.reorder_label_fields(all_keys)
    assert [f["field_key"] for f in store.list_label_fields()] == all_keys
    store.update_label_field(f_long["field_key"], visible=False)
    assert f_long["field_key"] not in {f["field_key"] for f in store.list_label_fields(visible_only=True)}

    # Custom fields appear in FTS5 search!
    assert any(r["id"] == rec["id"] for r in store.search_files("350gsm"))
    assert any(r["id"] == rec["id"] for r in store.search_files("metallic"))
    assert any(r["id"] == rec["id"] for r in store.search_files("Kraft"))

    # Custom fields (with renamed labels!) appear in Save Prompt output
    store.add_workspace_file(sample)
    bundle = save_workspace_prompt_bundle(
        store,
        data_paths["media_dir"],
        tmp_path / "output",
        bundle_name="custom-check",
        now_dt=datetime(2026, 12, 28, 17, 30, 0),
    )
    md = (bundle / "prompt.md").read_text(encoding="utf-8")
    assert "**Customer:** Apex" in md
    assert "**Card Material:** Kraft" in md
    assert "**GSM Weight:** 350gsm" in md
    assert "**Finishes:** Foil, Emboss" in md
    assert "**Double Sided:** Yes" in md
    assert "**Due Date:** 2027-01-15" in md

    # Edit choice lists: statuses, element types, link types, job steps
    s_new = store.add_choice_item("status", "Needs Client OK")
    assert any(x["item_key"] == s_new["item_key"] for x in store.list_choice_items("status"))
    e_new = store.add_choice_item("element_type", "custom badge")
    assert any(x["label"] == "custom badge" for x in store.list_choice_items("element_type"))
    l_new = store.add_choice_item("link_type", "Print pair")
    assert any(x["item_key"] == l_new["item_key"] for x in store.list_choice_items("link_type"))
    j_new = store.add_choice_item("job_step", "Lamination")
    assert any(x["item_key"] == j_new["item_key"] for x in store.list_choice_items("job_step"))

    # Usage protection check for status / element_type
    assert store.count_choice_usage("status", "done") == 1

    # Reset to default restores built-in labels & visibility WITHOUT losing saved data!
    store.reset_label_schema_to_default()
    assert store.get_label_field("client_brand")["label"] == "Client / Brand"
    assert store.get_file_record(rec["id"])["client_brand"] == "Apex"
    assert store.get_file_record(rec["id"])["custom_fields"][f_short["field_key"]] == "350gsm"

    # Backup & restore preserves custom fields & definitions
    backup_root = tmp_path / "backups"
    store.checkpoint()
    bk_dir = create_backup(data_paths["db_path"], data_paths["media_dir"], backup_root, label_suffix="part3")
    store.close()
    restore_root = tmp_path / "restored"
    restore_backup(bk_dir, restore_root / "db.sqlite", restore_root / "media")
    restored = DataStore(restore_root / "db.sqlite", lib)
    assert restored.get_file_record(rec["id"])["custom_fields"][f_short["field_key"]] == "350gsm"
    assert restored.get_label_field(f_drop["field_key"])["label"] == "Card Material"
    restored.close()


def test_edit_label_panel_menu_and_live_reload(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sample = lib / "test.cdr"
    sample.write_bytes(b"syn")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    # Edit > Customize Fields… exists in Edit menu
    edit_texts = [a.text() for a in win.menu_edit.actions() if a.text()]
    assert "Customize Fields…" in edit_texts

    # File menu is domain-agnostic: hides CorelDRAW unless a .cdr file is selected,
    # and labels single image files "Open in Image Editor"
    win._update_file_menu_state()
    assert win.act_open_corel.isVisible() is False
    assert win.act_open_default.text() == "Open in Default App"
    tools_texts = [a.text() for a in win.menu_tools.actions() if a.text()]
    assert "Workflow Canvas" in tools_texts

    # Dialog constructs cleanly
    dlg = LabelEditorDialog(store, parent=win)
    assert dlg.fields_list.count() >= 7
    dlg.close()

    # Adding a custom field and reloading inspector shows it immediately
    cf = store.add_custom_label_field("Foil Color", "dropdown", options=["Gold", "Silver"])
    win.inspector.show_selection([sample])
    win.inspector.reload_field_schema(reload_current=True)
    app.processEvents()
    assert cf["field_key"] in win.inspector._custom_widgets
    win.close()
    app.processEvents()
