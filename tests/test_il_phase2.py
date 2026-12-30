"""IL Phase 2 tests: InspectorPane clean comboboxes, commit-only remember, Style Tags parity, summaries, Tab & Ctrl+S."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QEvent, QIODevice, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtWidgets import QApplication, QCompleter, QLineEdit

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.inspector_pane import InspectorPane
from app.ui.workspace_inspector import _ManageTagsDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _tiny_png_bytes() -> bytes:
    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _make_pane(tmp_path: Path) -> tuple[InspectorPane, DataStore, Path]:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    thumbs = ThumbnailService(data_paths["cache_dir"])
    pane = InspectorPane(store, thumbs, media_dir=data_paths["media_dir"])
    sample = tmp_path / "item.png"
    sample.write_bytes(_tiny_png_bytes())
    return pane, store, sample


def _clear_action(le: QLineEdit):
    for act in le.actions():
        if act.toolTip() == "Clear value":
            return act
    return None


def test_commit_only_remember_no_midtype_prefix_pollution(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        cf = store.add_custom_label_field("Finish", "dropdown", options=["Matte"], is_advanced=True)
        pane.reload_field_schema(reload_current=False)
        pane.show_selection([sample])

        custom_combo = pane._custom_widgets[cf["field_key"]][1]

        # Mid-typing + flush_save() must NOT pollute remembered dropdown options
        pane.product_combo.setCurrentText("Ho")
        pane.design_type_combo.setCurrentText("Lea")
        pane.prod_type_combo.setCurrentText("UV")
        pane.approval_combo.setCurrentText("On ")
        custom_combo.setCurrentText("Glo")
        assert pane.flush_save() is True

        assert "Ho" not in store.get_label_field("product")["options"]
        assert "Lea" not in store.get_label_field("design_type")["options"]
        assert "UV" not in store.get_label_field("production_type")["options"]
        assert "On " not in store.get_label_field("approval_status")["options"]
        assert "Glo" not in store.get_label_field(cf["field_key"])["options"]

        # Explicit Enter commit DOES remember
        pane.product_combo.setCurrentText("Magazine")
        pane.product_combo.lineEdit().returnPressed.emit()
        assert "Magazine" in store.get_label_field("product")["options"]

        # Explicit editingFinished (blur) DOES remember
        pane.design_type_combo.setCurrentText("Illustration")
        pane.design_type_combo.lineEdit().editingFinished.emit()
        assert "Illustration" in store.get_label_field("design_type")["options"]

        # Explicit dropdown activated DOES remember
        pane.prod_type_combo.addItem("UV Print")
        pane.prod_type_combo.setCurrentText("UV Print")
        pane.prod_type_combo.activated.emit(pane.prod_type_combo.count() - 1)
        assert "UV Print" in store.get_label_field("production_type")["options"]

        # Explicit completer pick DOES remember
        pane.approval_combo.completer().activated.emit("On Hold")
        assert "On Hold" in store.get_label_field("approval_status")["options"]

        # Custom dropdown explicit Enter DOES remember
        custom_combo.setCurrentText("Glossy")
        custom_combo.lineEdit().returnPressed.emit()
        assert "Glossy" in store.get_label_field(cf["field_key"])["options"]
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_inline_clear_buttons_and_status_reset(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        cf = store.add_custom_label_field("Finish", "dropdown", options=["Matte", "Gloss"], is_advanced=True)
        pane.reload_field_schema(reload_current=False)
        pane.show_selection([sample])

        custom_combo = pane._custom_widgets[cf["field_key"]][1]

        # Status clear button stays hidden for Unlabeled, shows when non-Unlabeled, resets to Unlabeled
        assert pane.status_clear_btn.isHidden() is True
        pane.status_combo.setCurrentIndex(pane.status_combo.findData("done"))
        assert pane.status_clear_btn.isHidden() is False
        pane.status_clear_btn.click()
        assert str(pane.status_combo.currentData()) == "unlabeled"
        assert pane.status_clear_btn.isHidden() is True

        # Client clear action
        pane.client_edit.setText("Demo Studio")
        c_act = _clear_action(pane.client_edit)
        assert c_act is not None and c_act.isVisible() is True
        c_act.trigger()
        assert pane.client_edit.text() == ""
        assert c_act.isVisible() is False

        # All built-in editable combos + custom dropdown trailing × clear actions
        for combo in (
            pane.product_combo,
            pane.design_type_combo,
            pane.prod_type_combo,
            pane.approval_combo,
            custom_combo,
        ):
            combo.setCurrentText("SampleValue")
            act = _clear_action(combo.lineEdit())
            assert act is not None and act.isVisible() is True
            act.trigger()
            assert combo.currentText() == ""
            assert act.isVisible() is False
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_match_contains_completer_and_esc_closes_popup_only(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        pane.show()
        pane.show_selection([sample])
        orig_file_id = pane._current_file_id
        pane.more_details.set_expanded(True)

        for combo in (
            pane.product_combo,
            pane.design_type_combo,
            pane.prod_type_combo,
            pane.approval_combo,
        ):
            comp = combo.completer()
            assert comp is not None
            assert comp.caseSensitivity() == Qt.CaseSensitivity.CaseInsensitive
            assert comp.filterMode() == Qt.MatchFlag.MatchContains

        # Filter substring "ove" should match "Cover"
        comp = pane.design_type_combo.completer()
        comp.setCompletionPrefix("ove")
        assert comp.completionCount() >= 1
        assert "cover" in comp.currentCompletion().lower()

        # Open dropdown popup and send Esc -> closes popup only, keeps selected file
        pane.design_type_combo.showPopup()
        _app().processEvents()
        assert pane.has_open_combo_or_completer_popup() is True

        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        handled = pane.eventFilter(pane.design_type_combo.lineEdit(), esc)
        assert handled is True
        assert pane.has_open_combo_or_completer_popup() is False
        assert pane._current_file_id == orig_file_id
    finally:
        pane.close()
        pane.thumbnails.shutdown()
        store.close()


def test_manage_tags_shares_hidden_table_and_ranked_suggestions(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        f2 = tmp_path / "item2.png"
        f2.write_bytes(_tiny_png_bytes() + b"2")
        r1 = store.get_or_register_file(sample)
        r2 = store.get_or_register_file(f2)
        store.save_file_labels(r1["id"], style_tags_raw="foil, rare")
        store.save_file_labels(r2["id"], style_tags_raw="foil, minimal")

        pane.show_selection([sample])
        pane.refresh_tag_suggestions()
        names = pane.tags_edit.suggestion_names()
        # 'foil' has count 2 so it ranks first
        assert names[0].lower() == "foil"

        # Hiding 'rare' via _ManageTagsDialog keeps applied tag on file, removes from suggestions
        def _hide_rare(self_dlg):
            for i in range(self_dlg.list_widget.count()):
                it = self_dlg.list_widget.item(i)
                if it.data(Qt.ItemDataRole.UserRole)["name"].lower() == "rare":
                    it.setSelected(True)
            self_dlg.hide_selected()
            return self_dlg.changed

        with patch.object(_ManageTagsDialog, "exec", _hide_rare):
            changed = pane.open_manage_tags_dialog()
        assert changed is True

        assert "rare" not in [n.lower() for n in pane.tags_edit.suggestion_names()]
        assert "rare" in [s["name"].lower() for s in store.list_tag_stats(include_hidden=True)]
        # Applied tag on file stays untouched!
        assert "rare" in (store.get_file_record(r1["id"])["style_tags_raw"] or "").lower()
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_more_details_summary_and_note_char_count_live(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        pane.show_selection([sample])
        assert pane.note_char_count.isHidden() is True
        assert pane.more_details.toggle_btn.text() == "More details (product, type, tags)"

        # Note char count updates live
        pane.note_edit.setPlainText("Hello!")
        assert pane.note_char_count.isHidden() is False
        assert pane.note_char_count.text() == "6"

        # Collapsed summary updates live
        pane.prod_type_combo.setCurrentText("Dai")
        pane.approval_combo.setCurrentText("Approved")
        pane.tags_edit.add_tag("foil")
        pane.tags_edit.add_tag("emboss")
        txt = pane.more_details.toggle_btn.text()
        assert txt == "More details · Dai · Approved · 2 tags"

        # Clearing updates summary immediately
        _clear_action(pane.prod_type_combo.lineEdit()).trigger()
        assert pane.more_details.toggle_btn.text() == "More details · Approved · 2 tags"

        # Expanding restores full title
        pane.more_details.set_expanded(True)
        assert pane.more_details.toggle_btn.text() == "More details (product, type, tags)"
        pane.more_details.set_expanded(False)
        assert pane.more_details.toggle_btn.text() == "More details · Approved · 2 tags"

        # Flush and undo refreshes summary & char count
        assert pane.flush_save() is True
        pane.note_edit.setPlainText("")
        assert pane.note_char_count.isHidden() is True
    finally:
        pane.thumbnails.shutdown()
        store.close()


def _next_tab_stop(widget):
    cur = widget.nextInFocusChain()
    for _ in range(12):
        if cur is None or cur is widget:
            return cur
        if cur.objectName() != "qt_scrollarea_viewport" and (cur.focusPolicy() & Qt.FocusPolicy.TabFocus):
            return cur
        cur = cur.nextInFocusChain()
    return cur


def test_tab_order_and_ctrl_s_immediate_flush(tmp_path: Path) -> None:
    pane, store, sample = _make_pane(tmp_path)
    try:
        pane.show_selection([sample])
        # Verify explicit Tab chain order matches top-to-bottom form flow
        assert _next_tab_stop(pane.status_combo) is pane.status_clear_btn
        assert _next_tab_stop(pane.status_clear_btn) is pane.client_edit
        assert _next_tab_stop(pane.client_edit) is pane.note_edit
        assert _next_tab_stop(pane.note_edit) is pane.more_details.toggle_btn
        assert _next_tab_stop(pane.more_details.toggle_btn) is pane.product_combo

        # Ctrl+S inside InspectorPane input flushes immediately
        pane.client_edit.setText("CtrlS Brand")
        assert pane._dirty is True
        key_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        handled = pane.eventFilter(pane.client_edit, key_ev)
        assert handled is True
        assert pane._dirty is False
        rec = store.get_file_by_path(sample)
        assert rec is not None and rec["client_brand"] == "CtrlS Brand"
    finally:
        pane.thumbnails.shutdown()
        store.close()
