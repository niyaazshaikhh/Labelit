"""IL Phase 5 tests: choice reorder, keyboard engine, live usage counts & full sign-off."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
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


def test_store_reorder_choice_items_persists_for_label_lists_and_element_types(tmp_path: Path) -> None:
    _dlg, store = _make_dialog(tmp_path)
    try:
        # 1. Standard label_lists (status)
        orig_statuses = [r["item_key"] for r in store.list_choice_items("status", active_only=False)]
        assert len(orig_statuses) >= 2
        reversed_statuses = list(reversed(orig_statuses))
        store.reorder_choice_items("status", reversed_statuses)
        assert [r["item_key"] for r in store.list_choice_items("status", active_only=False)] == reversed_statuses

        # 2. element_types table
        orig_elems = [r["item_key"] for r in store.list_choice_items("element_type", active_only=False)]
        if len(orig_elems) < 2:
            store.add_choice_item("element_type", "Footer")
            store.add_choice_item("element_type", "Headline")
            orig_elems = [r["item_key"] for r in store.list_choice_items("element_type", active_only=False)]
        rev_elems = list(reversed(orig_elems))
        store.reorder_choice_items("element_type", rev_elems)
        assert [r["item_key"] for r in store.list_choice_items("element_type", active_only=False)] == rev_elems
    finally:
        _dlg._allow_close = True
        _dlg.close()
        store.close()


def test_choice_up_down_buttons_boundaries_and_selection_preserved(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        n = dlg.choices_list.count()
        assert n >= 2

        # No choice selected -> both Up and Down disabled
        dlg.choices_list.setCurrentRow(-1)
        assert dlg.choice_up_btn.isEnabled() is False
        assert dlg.choice_down_btn.isEnabled() is False

        # Row 0 -> Up disabled, Down enabled
        dlg.choices_list.setCurrentRow(0)
        moved_key = dlg.choices_list.item(0).data(Qt.ItemDataRole.UserRole)["item_key"]
        second_key = dlg.choices_list.item(1).data(Qt.ItemDataRole.UserRole)["item_key"]
        assert dlg.choice_up_btn.isEnabled() is False
        assert dlg.choice_down_btn.isEnabled() is True

        # Move row 0 down -> now row 1, selection preserved, persisted in DB
        dlg.choice_down_btn.click()
        assert dlg.choices_list.currentRow() == 1
        assert dlg.choices_list.currentItem().data(Qt.ItemDataRole.UserRole)["item_key"] == moved_key
        assert dlg.choices_list.item(0).data(Qt.ItemDataRole.UserRole)["item_key"] == second_key
        db_order = [r["item_key"] for r in store.list_choice_items("status", active_only=False)]
        assert db_order[0] == second_key and db_order[1] == moved_key

        # Move back up to row 0
        dlg.choice_up_btn.click()
        assert dlg.choices_list.currentRow() == 0
        assert dlg.choice_up_btn.isEnabled() is False

        # Last row -> Down disabled
        dlg.choices_list.setCurrentRow(n - 1)
        assert dlg.choice_down_btn.isEnabled() is False
        assert dlg.choice_up_btn.isEnabled() is True
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_keyboard_engine_ctrl_s_f2_double_click_delete_and_input_isolation(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        # 1. Ctrl+S on Fields tab saves current field and clears _field_dirty
        dlg.tabs.setCurrentIndex(0)
        key0 = dlg._selected_field_key
        dlg.f_label_edit.setText("CtrlS Renamed")
        assert dlg._field_dirty is True
        ctrl_s = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        assert dlg.eventFilter(dlg.f_label_edit, ctrl_s) is True
        assert dlg._field_dirty is False
        assert store.get_label_field(key0)["label"] == "CtrlS Renamed"

        # 2. Delete on fields_list triggers _delete_field()
        f2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
        del_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        with patch.object(dlg, "_delete_field") as mock_del_field:
            assert dlg.eventFilter(dlg.fields_list, del_ev) is True
            assert mock_del_field.call_count == 1
            # Typing Delete inside QLineEdit / QPlainTextEdit MUST NOT trigger _delete_field()
            assert dlg.eventFilter(dlg.f_label_edit, del_ev) is False
            assert dlg.eventFilter(dlg.f_opts_edit, del_ev) is False
            assert mock_del_field.call_count == 1

        # 3. F2 & Double-Click on choices_list trigger _rename_choice(); Delete triggers _delete_choice()
        dlg.tabs.setCurrentIndex(1)
        dlg.choices_list.setCurrentRow(0)
        with patch.object(dlg, "_rename_choice") as mock_ren:
            assert dlg.eventFilter(dlg.choices_list, f2) is True
            assert mock_ren.call_count == 1
            # Double-click signal
            dlg.choices_list.itemDoubleClicked.emit(dlg.choices_list.item(0))
            assert mock_ren.call_count == 2
            # Ignored inside text inputs
            assert dlg.eventFilter(dlg.new_choice_edit, f2) is False
            assert mock_ren.call_count == 2

        with patch.object(dlg, "_delete_choice") as mock_del_choice:
            assert dlg.eventFilter(dlg.choices_list, del_ev) is True
            assert mock_del_choice.call_count == 1
            assert dlg.eventFilter(dlg.new_choice_edit, del_ev) is False
            assert mock_del_choice.call_count == 1
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()


def test_live_usage_counts_on_fields_and_choices_lists(tmp_path: Path) -> None:
    dlg, store = _make_dialog(tmp_path)
    try:
        f1 = tmp_path / "a.cdr"
        f2 = tmp_path / "b.cdr"
        f1.write_bytes(b"a")
        f2.write_bytes(b"b")
        r1 = store.get_or_register_file(f1)
        r2 = store.get_or_register_file(f2)
        store.save_file_labels(r1["id"], status="done", client_brand="Acme")
        store.save_file_labels(r2["id"], status="done", client_brand="Beta")

        dlg._reload_fields()
        dlg._reload_list_items()

        # Field usage count on client_brand row & tooltip
        brand_item = next(
            dlg.fields_list.item(i)
            for i in range(dlg.fields_list.count())
            if dlg.fields_list.item(i).data(Qt.ItemDataRole.UserRole) == "client_brand"
        )
        assert "2 files" in brand_item.text()
        assert "2 files" in brand_item.toolTip()

        # Unused field shows 'unused'
        prod_item = next(
            dlg.fields_list.item(i)
            for i in range(dlg.fields_list.count())
            if dlg.fields_list.item(i).data(Qt.ItemDataRole.UserRole) == "product"
        )
        assert "unused" in prod_item.text()

        # Choice usage count on 'done' status row & tooltip
        done_item = next(
            dlg.choices_list.item(i)
            for i in range(dlg.choices_list.count())
            if dlg.choices_list.item(i).data(Qt.ItemDataRole.UserRole)["item_key"] == "done"
        )
        assert "2 used" in done_item.text()
        assert "2 used" in done_item.toolTip()

        # Adding a new unused choice shows 'unused' immediately
        dlg.new_choice_edit.setText("Review")
        dlg.choice_add_btn.click()
        rev_item = next(
            dlg.choices_list.item(i)
            for i in range(dlg.choices_list.count())
            if dlg.choices_list.item(i).data(Qt.ItemDataRole.UserRole)["label"] == "Review"
        )
        assert "unused" in rev_item.text()
    finally:
        dlg._allow_close = True
        dlg.close()
        store.close()
