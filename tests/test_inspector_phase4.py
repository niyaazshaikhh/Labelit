"""Inspector Phase 4 tests: applied tag pills vs suggestions, pollution prevention, Manage Tags, smart comboboxes & inline clear."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.tag_chips import _SuggestionChip
from app.ui.workspace_inspector import _ManageTagsDialog


def _make_png(path: Path) -> None:
    img = QImage(120, 90, QImage.Format.Format_ARGB32)
    img.fill(QColor("#2266AA"))
    assert img.save(str(path), "PNG")


def _make_win(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "sample.png"
    _make_png(sample)
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        inspector_more_expanded=True,
    )
    store = DataStore(dp["db_path"], lib)
    ws1 = store.list_workspaces()[0]["id"]
    store.add_workspace_file(sample, workspace_id=ws1)
    # Seed 11 ranked tags (usage count desc) including junk typos
    frec = store.get_or_register_file(sample)
    store.save_file_labels(frec["id"], style_tags_raw="minimal, foil, vintage, paper, kraft, glossy, smooth, matte, emboss, Just an, siez")
    ws2 = store.create_workspace("WS2", is_temp=True, activate=False)["id"]
    store.save_workspace_labels(ws2, style_tags_raw="foil, minimal, foil_extra")
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 860)
    win.show()
    win.activateWindow()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, ws1, ws2, sample


def test_applied_pills_dedupe_backspace_and_no_partial_prefix_pollution(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, _sample = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        te = wi.tags_edit

        # Typing partial text MUST NOT commit or pollute suggestions
        te.input_edit.setFocus()
        QTest.keyClicks(te.input_edit, "Just an si")
        app.processEvents()
        assert te.tags() == []
        wi.flush_save()
        assert "Just an si" not in store.list_all_tags()

        # Enter commits trimmed tag; comma commits next; duplicate rejected case-insensitively
        te.input_edit.setText("  Minimal  ")
        QTest.keyClick(te.input_edit, Qt.Key.Key_Return)
        app.processEvents()
        assert te.tags() == ["Minimal"]
        te.input_edit.setText("minimal")
        QTest.keyClick(te.input_edit, Qt.Key.Key_Return)
        app.processEvents()
        assert te.tags() == ["Minimal"]
        te.input_edit.setText("foil,")
        app.processEvents()
        assert te.tags() == ["Minimal", "foil"]

        # Distinct filled pills created & hidden from suggestion chips
        assert len(te.selected_holder.findChildren(object, "tagAppliedPill")) == 2
        shown_sug = [c.tag.lower() for c in te.suggest_chips_wrap.findChildren(_SuggestionChip)]
        assert "minimal" not in shown_sug and "foil" not in shown_sug

        # Backspace on empty input removes last applied tag pill immediately
        QTest.keyClick(te.input_edit, Qt.Key.Key_Backspace)
        app.processEvents()
        assert te.tags() == ["Minimal"]
        assert ws1 != ""
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_suggestion_ranking_more_toggle_non_destructive_hide_and_manage_dialog(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, ws2, _sample = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        te = wi.tags_edit
        # Ranking: foil & minimal used 2x (top of stats)
        stats = store.list_tag_stats()
        assert stats[0]["count"] == 2 and stats[1]["count"] == 2
        assert {stats[0]["name"].lower(), stats[1]["name"].lower()} == {"foil", "minimal"}

        # Capped at 8 initial suggestion chips with '+N more' toggle
        chips_collapsed = te.suggest_chips_wrap.findChildren(_SuggestionChip)
        assert len(chips_collapsed) == 8
        assert te.more_toggle_btn is not None and "more" in te.more_toggle_btn.text()
        te.more_toggle_btn.click()
        app.processEvents()
        chips_expanded = te.suggest_chips_wrap.findChildren(_SuggestionChip)
        assert len(chips_expanded) > 8
        assert te.more_toggle_btn.text() == "Show less"

        # Hiding junk suggestion removes it from suggestions WITHOUT wiping applied tags on WS2!
        win._on_delete_tag_suggestion("foil")
        app.processEvents()
        assert "foil" not in [t.lower() for t in store.list_all_tags()]
        assert "foil" in (store.get_workspace(ws2)["style_tags_raw"] or "").lower()

        # Manage Tags dialog lists usage counts & safely prunes selected junk
        dlg = _ManageTagsDialog(store, win)
        assert dlg.list_widget.count() > 0
        # Select 'siez' and hide it
        for r in range(dlg.list_widget.count()):
            st = dlg.list_widget.item(r).data(Qt.ItemDataRole.UserRole)
            if st["name"] == "siez":
                dlg.list_widget.item(r).setSelected(True)
                break
        assert dlg.hide_selected() == 1
        assert "siez" not in store.list_all_tags()

        # Delete Everywhere prompts when still applied
        for r in range(dlg.list_widget.count()):
            st = dlg.list_widget.item(r).data(Qt.ItemDataRole.UserRole)
            if st["name"] == "Just an":
                dlg.list_widget.item(r).setSelected(True)
                break
        with patch("app.ui.dialog_base.ask_confirm", return_value=False) as mock_c:
            assert dlg.delete_selected_everywhere() == 0
            assert mock_c.call_count == 1
        dlg._dlg.close()
        assert ws1 != ws2
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_smart_comboboxes_clear_buttons_no_midtype_remember_and_more_summary(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws1, _ws2, _sample = _make_win(tmp_path)
    try:
        wi = win.workspace_inspector
        # Mid-typing partial prefix MUST NOT be added to saved dropdown options on debounced autosave!
        wi.product_combo.setCurrentText("HalfTyp")
        wi._dirty = True
        wi.flush_save()
        opts_after_partial = [o.lower() for o in (store.get_label_field("product")["options"] or [])]
        assert "halftyp" not in opts_after_partial

        # Explicit commit (Enter) DOES remember option
        wi.product_combo.setCurrentText("Brochure")
        wi.product_combo.lineEdit().returnPressed.emit()
        app.processEvents()
        opts_after_commit = [o.lower() for o in (store.get_label_field("product")["options"] or [])]
        assert "brochure" in opts_after_commit

        # Substring MatchContains completer + crisp inline clear action configured on all editable combos
        for combo in (wi.product_combo, wi.design_type_combo, wi.prod_type_combo, wi.approval_combo):
            assert len(combo.lineEdit().actions()) >= 1
            assert combo.completer().filterMode() == Qt.MatchFlag.MatchContains
            assert combo.completer().caseSensitivity() == Qt.CaseSensitivity.CaseInsensitive
        assert len(wi.client_edit.actions()) >= 1

        # Status clear button resets to Unlabeled
        idx_ip = wi.status_combo.findData("in_progress")
        wi.status_combo.setCurrentIndex(idx_ip)
        app.processEvents()
        assert wi.status_clear_btn.isVisible()
        wi.status_clear_btn.click()
        app.processEvents()
        assert wi.status_combo.currentData() == "unlabeled"
        assert not wi.status_clear_btn.isVisible()

        # Live More fields collapsed summary updates on edit/clear
        wi.prod_type_combo.setCurrentText("Dai")
        wi.approval_combo.setCurrentText("Approved")
        wi.tags_edit.add_tag("emboss")
        wi.more_details.set_expanded(False)
        app.processEvents()
        summary = wi.more_details.toggle_btn.text()
        assert "Brochure" in summary and "Dai" in summary and "Approved" in summary and "(+1)" in summary
        assert "1 tag" in wi.more_details.toggle_btn.toolTip()

        # Clearing Product immediately updates collapsed summary so '1 tag' surfaces inline
        wi.product_combo.setCurrentText("")
        app.processEvents()
        summary_after_clear = wi.more_details.toggle_btn.text()
        assert "Dai" in summary_after_clear and "Approved" in summary_after_clear and "1 tag" in summary_after_clear

        # Esc closes completer popup only without clearing tray selection
        order = list(win.workspace._selection_order)
        win.workspace._selected_row_ids = {order[0]}
        win.workspace._sync_card_selection_visuals()
        wi.more_details.set_expanded(True)
        wi.product_combo.showPopup()
        app.processEvents()
        win._on_escape()
        app.processEvents()
        assert win.workspace.selected_row_ids() == [order[0]]
        assert ws1 != ""
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_wheel_over_closed_combos_scrolls_panel_not_values(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _ws1, _ws2, _sample = _make_win(tmp_path)
    try:
        win.resize(1280, 560)
        win.show()
        wi = win.workspace_inspector
        wi.more_details.set_expanded(True)
        app.processEvents()
        app.processEvents()

        # Populate distinct values so any accidental change is unmistakable
        wi.status_combo.setCurrentIndex(0)
        for combo in (wi.product_combo, wi.design_type_combo, wi.prod_type_combo, wi.approval_combo):
            if combo.count() < 2:
                combo.addItems(["OptionA", "OptionB"])
            combo.setCurrentIndex(0)

        sb = wi.fields_scroll.verticalScrollBar()
        assert sb.maximum() > 0

        def _wheel(dy: int) -> QWheelEvent:
            return QWheelEvent(
                QPointF(10, 10),
                QPointF(10, 10),
                QPoint(0, 0),
                QPoint(0, dy),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )

        # 1) Scrolling over closed Workspace Status & More-fields combos (and inner lineEdits) scrolls panel instead
        targets = [wi.status_combo, wi.product_combo, wi.product_combo.lineEdit(), wi.design_type_combo, wi.prod_type_combo, wi.approval_combo]
        for w in targets:
            sb.setValue(0)
            before_val = w.currentText() if hasattr(w, "currentText") else wi.product_combo.currentText()
            app.sendEvent(w, _wheel(-120))
            app.processEvents()
            after_val = w.currentText() if hasattr(w, "currentText") else wi.product_combo.currentText()
            assert after_val == before_val, f"{w} changed value on wheel scroll"
            assert sb.value() > 0, f"scrolling over {w} failed to scroll fields_scroll"

        # 2) When dropdown popup IS open, event filter does not hijack wheel from the popup
        wi.product_combo.showPopup()
        app.processEvents()
        assert wi.eventFilter(wi.product_combo, _wheel(-120)) is False
        wi.product_combo.hidePopup()

        # 3) Same guard protects InspectorPane combos (including multi-select m_* combos)
        ip = win.inspector
        for combo in (ip.status_combo, ip.product_combo, ip.m_status_combo, ip.m_product_combo):
            if combo.count() < 2:
                combo.addItems(["Alpha", "Beta"])
            combo.setCurrentIndex(0)
            before = combo.currentText()
            app.sendEvent(combo, _wheel(-120))
            app.processEvents()
            assert combo.currentText() == before
    finally:
        win.close()
        app.processEvents()
        store.close()
