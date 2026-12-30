"""IL Phase 4 tests: LabelEditorDialog dirty protection, inline validation & boundary-aware buttons."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.ui.label_editor_dialog import LabelEditorDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _make_dialog(tmp_path: Path) -> tuple[LabelEditorDialog, DataStore]:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    dlg = LabelEditorDialog(store)
    return dlg, store


def test_dirty_tracking_across_all_field_widgets_and_save_clears(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        cf = store.add_custom_label_field("Finish", "dropdown", options=["Matte", "Gloss"])
        dlg._reload_fields(select_key=cf["field_key"])
        assert dlg._field_dirty is False
        assert dlg.field_dirty_lbl.isHidden() is True

        # Each editable widget sets _field_dirty = True and reveals 'Unsaved changes'
        edits = [
            lambda: dlg.f_label_edit.setText("Surface Finish"),
            lambda: dlg.f_type_combo.setCurrentIndex(max(0, dlg.f_type_combo.findData("multi_select"))),
            lambda: dlg.f_visible_chk.setChecked(not dlg.f_visible_chk.isChecked()),
            lambda: dlg.f_adv_chk.setChecked(not dlg.f_adv_chk.isChecked()),
            lambda: dlg.f_placeholder_edit.setText("e.g. Matte"),
            lambda: dlg.f_help_edit.setText("Choose the print finish."),
            lambda: dlg.f_opts_edit.setPlainText("Matte\nGloss\nSpot UV"),
        ]
        for fn in edits:
            dlg._set_field_dirty(False)
            assert dlg._field_dirty is False
            fn()
            assert dlg._field_dirty is True
            assert dlg.field_dirty_lbl.isHidden() is False
            assert dlg.field_dirty_lbl.text() == "Unsaved changes"

        # Saving clears dirty flag & indicator
        assert dlg._save_current_field() is True
        assert dlg._field_dirty is False
        assert dlg.field_dirty_lbl.isHidden() is True
        assert store.get_label_field(cf["field_key"])["label"] == "Surface Finish"
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_row_switch_while_dirty_cancel_discard_save_and_invalid_stay(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        assert dlg.fields_list.count() >= 2
        row0_key = str(dlg.fields_list.item(0).data(256))
        row1_key = str(dlg.fields_list.item(1).data(256))
        orig_row0_label = store.get_label_field(row0_key)["label"]

        # 1. Cancel restores previous row cleanly without losing typed edit
        dlg.f_label_edit.setText("Temp Cancel")
        assert dlg._field_dirty is True
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="cancel") as mock_ask:
            dlg.fields_list.setCurrentRow(1)
            assert mock_ask.call_count == 1
        assert dlg.fields_list.currentRow() == 0
        assert dlg._selected_field_key == row0_key
        assert dlg.f_label_edit.text() == "Temp Cancel"
        assert dlg._field_dirty is True

        # 2. Discard clears dirty and moves to target row without persisting
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="discard"):
            dlg.fields_list.setCurrentRow(1)
        assert dlg.fields_list.currentRow() == 1
        assert dlg._selected_field_key == row1_key
        assert dlg._field_dirty is False
        assert store.get_label_field(row0_key)["label"] == orig_row0_label

        # 3. Save with EMPTY label fails inline validation and STAYS on current field
        dlg.f_label_edit.setText("   ")
        assert dlg._field_dirty is True
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="save"):
            dlg.fields_list.setCurrentRow(0)
        assert dlg.fields_list.currentRow() == 1
        assert dlg._selected_field_key == row1_key
        assert dlg.f_error_lbl.isHidden() is False
        assert "cannot be empty" in dlg.f_error_lbl.text().lower()

        # 4. Save with VALID label persists and moves to target row
        dlg.f_label_edit.setText("Renamed Row 1")
        assert dlg.f_error_lbl.isHidden() is True
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="save"):
            dlg.fields_list.setCurrentRow(0)
        assert dlg.fields_list.currentRow() == 0
        assert dlg._selected_field_key == row0_key
        assert dlg._field_dirty is False
        assert store.get_label_field(row1_key)["label"] == "Renamed Row 1"
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_close_dialog_while_dirty_honors_cancel_discard_save(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        key0 = dlg._selected_field_key
        orig_lbl = store.get_label_field(key0)["label"]

        # Cancel keeps dialog open via reject() / closeEvent()
        dlg.f_label_edit.setText("Pending Close")
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="cancel"):
            dlg.reject()
            ev = QCloseEvent()
            dlg.closeEvent(ev)
            assert ev.isAccepted() is False
        assert dlg._allow_close is False

        # Discard lets dialog close without saving
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="discard"):
            ev2 = QCloseEvent()
            dlg.closeEvent(ev2)
            assert ev2.isAccepted() is True
        assert store.get_label_field(key0)["label"] == orig_lbl

        # Save persists before closing via accept()
        dlg._allow_close = False
        dlg.f_label_edit.setText("Saved On Close")
        with patch("app.ui.label_editor_dialog.ask_choice", return_value="save"):
            dlg.accept()
        assert store.get_label_field(key0)["label"] == "Saved On Close"
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_inline_empty_label_validation_no_modal(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        with patch("app.ui.label_editor_dialog.show_warning", side_effect=AssertionError("no modal allowed")):
            dlg.f_label_edit.setText("")
            ok = dlg._save_current_field()
            assert ok is False
            assert dlg.f_error_lbl.isHidden() is False
            assert dlg.f_error_lbl.text() == "Field label cannot be empty"
            assert "border:" in dlg.f_label_edit.styleSheet().lower()

        # Typing valid text clears inline error & border immediately
        dlg.f_label_edit.setText("Valid Label")
        assert dlg.f_error_lbl.isHidden() is True
        assert dlg.f_label_edit.styleSheet() == ""
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_selection_and_boundary_aware_button_states(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        n = dlg.fields_list.count()
        assert n >= 2

        # Row 0: Up disabled, Down enabled
        dlg.fields_list.setCurrentRow(0)
        assert dlg.field_up_btn.isEnabled() is False
        assert dlg.field_down_btn.isEnabled() is True
        assert dlg.field_del_btn.isEnabled() is True
        assert dlg.field_save_btn.isEnabled() is True

        # Last row: Up enabled, Down disabled
        dlg.fields_list.setCurrentRow(n - 1)
        assert dlg.field_up_btn.isEnabled() is True
        assert dlg.field_down_btn.isEnabled() is False

        # No row selected (-1): Up, Down, Delete, Save & form controls disabled
        dlg.fields_list.setCurrentRow(-1)
        assert dlg.field_up_btn.isEnabled() is False
        assert dlg.field_down_btn.isEnabled() is False
        assert dlg.field_del_btn.isEnabled() is False
        assert dlg.field_save_btn.isEnabled() is False
        assert dlg.f_label_edit.isEnabled() is False

        # Lists tab: no choice selected disables rename/hide/delete; empty text disables Add
        dlg.choices_list.setCurrentRow(-1)
        assert dlg.choice_ren_btn.isEnabled() is False
        assert dlg.choice_hide_btn.isEnabled() is False
        assert dlg.choice_del_btn.isEnabled() is False
        dlg.new_choice_edit.setText("   ")
        assert dlg.choice_add_btn.isEnabled() is False
        dlg.new_choice_edit.setText("Custom Step")
        assert dlg.choice_add_btn.isEnabled() is True

        if dlg.choices_list.count() > 0:
            dlg.choices_list.setCurrentRow(0)
            assert dlg.choice_ren_btn.isEnabled() is True
            assert dlg.choice_hide_btn.isEnabled() is True
            assert dlg.choice_del_btn.isEnabled() is True
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_auto_field_icon_updates_live_and_covers_all_domains(tmp_path: Path) -> None:
    from app.ui.icons import ICONS_DIR, _FIELD_ICON_RULES, _FIELD_TYPE_ICON_FALLBACK, suggest_field_icon

    # Every icon name in rules & fallbacks exists locally on disk
    for _kws, ic in _FIELD_ICON_RULES:
        assert (ICONS_DIR / f"{ic}.svg").is_file(), f"missing bundled icon: {ic}"
    for ic in _FIELD_TYPE_ICON_FALLBACK.values():
        assert (ICONS_DIR / f"{ic}.svg").is_file(), f"missing fallback icon: {ic}"

    # Domain-agnostic automatic matching
    assert suggest_field_icon("Client / Brand") == "briefcase"
    assert suggest_field_icon("Patient Name") == "briefcase"
    assert suggest_field_icon("Repository URL") == "link"
    assert suggest_field_icon("Deadline") == "clock"
    assert suggest_field_icon("Dimensions") == "ruler"
    assert suggest_field_icon("Color Palette") == "palette"
    assert suggest_field_icon("Approval") == "circle-check"
    assert suggest_field_icon("Budget", "number") == "hash"
    assert suggest_field_icon("Mystery Field", "date") == "clock"

    # Live icon preview updates immediately as user types inside LabelEditorDialog
    dlg, store = _make_dialog(tmp_path)
    try:
        dlg.fields_list.setCurrentRow(0)
        dlg.f_label_edit.setText("Repository URL")
        assert "link" in dlg.f_icon_preview.toolTip().lower()
        dlg.f_label_edit.setText("Deadline")
        assert "clock" in dlg.f_icon_preview.toolTip().lower()
        dlg.f_label_edit.setText("Color Swatch")
        assert "palette" in dlg.f_icon_preview.toolTip().lower()
        assert not dlg.fields_list.item(0).icon().isNull()

        # Non-destructive Domain Preset applies labels + custom fields without deleting saved data
        assert dlg.preset_combo.count() >= 6
        demo_file = tmp_path / "demo.txt"
        demo_file.write_text("x", encoding="utf-8")
        rec = store.get_or_register_file(demo_file)
        store.save_file_labels(rec["id"], client_brand="Acme Labs")
        changed = dlg.apply_domain_preset("Software / UI", confirm=False)
        assert changed >= 6
        assert store.get_label_field("client_brand")["label"] == "Project / App"
        assert store.get_file_record(rec["id"])["client_brand"] == "Acme Labs"
        labels = [f["label"] for f in store.list_label_fields(visible_only=False)]
        assert "Repository URL" in labels and "Version" in labels
        # Re-applying is idempotent (no duplicate custom fields)
        dlg.apply_domain_preset("Software / UI", confirm=False)
        labels2 = [f["label"] for f in store.list_label_fields(visible_only=False)]
        assert labels2.count("Repository URL") == 1
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()
