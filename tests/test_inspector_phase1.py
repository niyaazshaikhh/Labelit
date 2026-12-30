"""Inspector Phase 1 tests: sticky header/footer, tooltips, [0] export guards, More fields summary & insp_* tokens."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors


def _make_png(path: Path) -> None:
    img = QImage(160, 120, QImage.Format.Format_ARGB32)
    img.fill(QColor("#2B7DE9"))
    assert img.save(str(path), "PNG")


def _make_win(tmp_path: Path, *, seed_files: int = 0):
    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "sample_cover.png"
    _make_png(sample)
    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark_modern",
        animation_mode="off",
        ws_more_details_expanded=False,
    )
    store = DataStore(dp["db_path"], lib)
    ws_id = store.list_workspaces()[0]["id"]
    for _ in range(seed_files):
        store.add_workspace_file(sample, workspace_id=ws_id)
    win = MainWindow(cfg, dp, store)
    win.resize(1380, 820)
    win.show()
    win.explorer.wait_for_load(2500)
    QApplication.processEvents()
    return win, store, ws_id, sample


def test_insp_theme_tokens_present_in_dark_and_light() -> None:
    required = {
        "insp_bg",
        "insp_divider",
        "insp_input_bg",
        "insp_input_border",
        "insp_input_hover_border",
        "insp_input_focus_border",
        "insp_combo_drop_bg",
        "insp_combo_drop_hover_bg",
        "insp_combo_chevron_fg",
        "insp_btn_disabled_bg",
        "insp_btn_disabled_fg",
        "insp_btn_disabled_border",
        "insp_pill_bg",
        "insp_pill_fg",
        "insp_pill_border",
        "insp_chip_bg",
        "insp_chip_fg",
        "insp_chip_border",
        "insp_summary_fg",
    }
    for mode in ("dark", "light"):
        colors = theme_colors(mode)
        missing = required - set(colors.keys())
        assert not missing, f"Missing insp_* tokens in {mode}: {sorted(missing)}"


def test_sticky_header_and_footer_at_short_height_and_tooltips(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _ws_id, _sample = _make_win(tmp_path, seed_files=1)
    try:
        wi = win.workspace_inspector
        # Expand More fields so middle area overflows at 720px height
        wi.more_details.set_expanded(True)
        win.resize(1320, 720)
        app.processEvents()

        # Sticky header & footer are siblings outside fields_scroll!
        assert not wi.fields_scroll.isAncestorOf(wi.sticky_header)
        assert not wi.fields_scroll.isAncestorOf(wi.sticky_footer)
        assert wi.sticky_header.isVisible()
        assert wi.sticky_footer.isVisible()
        assert wi.export_refs_btn.isVisible()
        assert wi.export_res_btn.isVisible()

        # Scroll middle area down — header and footer remain pinned at identical Y
        hdr_y = wi.sticky_header.geometry().top()
        ftr_y = wi.sticky_footer.geometry().top()
        sb = wi.fields_scroll.verticalScrollBar()
        assert sb.maximum() > 0, "Expected middle scroll area to overflow at 720px height"
        sb.setValue(sb.maximum())
        app.processEvents()
        assert wi.sticky_header.geometry().top() == hdr_y
        assert wi.sticky_footer.geometry().top() == ftr_y
        assert wi.sticky_footer.geometry().bottom() <= wi.height()

        # Workflow icon & count badge clarity
        assert "Workflow Canvas" in wi.workflow_btn.toolTip()
        assert "Open Workflow Canvas" in wi.workflow_btn.accessibleName()
        assert "1 reference in" in wi.meta_label.toolTip()
        assert "1 reference in" in wi.meta_label.accessibleName()

        # Workspace Status vs Approval distinct tooltips
        ws_tip = wi.status_combo.toolTip()
        ap_tip = wi.approval_combo.toolTip()
        assert "workspace" in ws_tip.lower() and "workflow progress" in ws_tip.lower()
        assert "client" in ap_tip.lower() and "sign-off" in ap_tip.lower()
        assert ws_tip != ap_tip
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_export_empty_state_guard_and_live_reenable(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws_id, sample = _make_win(tmp_path, seed_files=0)
    try:
        wi = win.workspace_inspector
        # Empty workspace [0]: both buttons disabled with helpful tooltip
        assert wi.meta_label.text() == "0"
        assert not wi.export_refs_btn.isEnabled()
        assert not wi.export_res_btn.isEnabled()
        assert wi.export_refs_btn.toolTip() == "Add items to workspace first"
        assert wi.export_res_btn.toolTip() == "Add items to workspace first"

        # Add 1 file -> live re-enable with non-destructive copy-only tooltips
        win.workspace.add_files([sample])
        app.processEvents()
        assert wi.meta_label.text() == "1"
        assert wi.export_refs_btn.isEnabled()
        assert wi.export_res_btn.isEnabled()
        assert "untouched" in wi.export_refs_btn.toolTip().lower()
        assert "copy-only" in wi.export_res_btn.toolTip().lower()

        # Remove reference -> disables again immediately
        win.workspace.remove_selected_cards_with_guard()
        app.processEvents()
        assert wi.meta_label.text() == "0"
        assert not wi.export_refs_btn.isEnabled()
        assert not wi.export_res_btn.isEnabled()
        assert len(store.list_workspace_items(ws_id)) == 0
        assert sample.exists()
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_more_fields_label_accuracy_and_collapsed_summary(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, ws_id, _sample = _make_win(tmp_path, seed_files=1)
    try:
        wi = win.workspace_inspector
        wi.more_details.set_expanded(False)
        app.processEvents()
        txt_empty = wi.more_details.toggle_btn.text()
        assert txt_empty == "More fields"
        tip_empty = wi.more_details.toggle_btn.toolTip()
        assert "Product" in tip_empty and "Approval" in tip_empty and "Tags" in tip_empty
        assert "step" not in txt_empty.lower()

        # Populate Production, Approval, and 2 tags -> collapsed summary shows them!
        store.save_workspace_labels(
            ws_id,
            production_type="Dai",
            approval_status="Approved",
            style_tags_raw="minimal, foil",
        )
        wi.load_workspace(ws_id)
        wi.more_details.set_expanded(False)
        app.processEvents()
        txt_pop = wi.more_details.toggle_btn.text()
        assert "Dai" in txt_pop
        assert "Approved" in txt_pop
        assert "2 tags" in txt_pop

        # Expanding restores full field-list header label
        wi.more_details.set_expanded(True)
        app.processEvents()
        assert wi.more_details.toggle_btn.text() == "More fields"
    finally:
        win.close()
        app.processEvents()
        store.close()
