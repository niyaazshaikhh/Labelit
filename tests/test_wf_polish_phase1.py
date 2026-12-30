"""Tests for Workflow Canvas Polish Phase 1:
- focusOutEvent / hideEvent interaction-state safety on _WorkflowGraphicsView (WF1)
- Centralized wf_* theme tokens in both _DARK and _LIGHT + live apply_theme() (WF4)
- WorkflowSearchBar explicit 'No matches' empty state (WF8)
- Toolbar clickable save-status pill (wf_save_pill) state transitions
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QHideEvent
from PySide6.QtWidgets import QApplication, QGraphicsScene

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.theme import _DARK, _LIGHT, build_palette, theme_colors
from app.ui.workflow_canvas import _WorkflowGraphicsView
from app.ui.workflow_nav import WorkflowSearchBar
from app.ui.workflow_nodes import StepNodeItem


def _make_window(tmp_path: Path, theme: str = "dark_modern"):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    f1 = lib / "cover_front.cdr"
    f1.write_bytes(b"synthetic-front-cover")

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "WF Polish")
    store.add_workspace_file(f1, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme=theme,
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    return win, store, ws, f1


def test_wf_tokens_present_in_dark_and_light():
    dark_wf = {k for k in _DARK if k.startswith("wf_")}
    light_wf = {k for k in _LIGHT if k.startswith("wf_")}
    assert dark_wf, "Expected wf_* tokens in _DARK"
    assert dark_wf == light_wf, f"Token mismatch: {dark_wf ^ light_wf}"
    required = {
        "wf_canvas_bg",
        "wf_grid_minor",
        "wf_grid_major",
        "wf_origin_axis",
        "wf_drop_border",
        "wf_drop_fill",
        "wf_wire_default",
        "wf_wire_rework",
        "wf_wire_selected",
        "wf_wire_preview",
        "wf_port_fill",
        "wf_port_border",
        "wf_port_highlight",
        "wf_port_snap",
        "wf_node_bg",
        "wf_node_border",
        "wf_node_sel_border",
        "wf_status_done",
        "wf_status_in_progress",
        "wf_status_missing",
        "wf_status_unlabeled",
        "wf_banner_found_bg",
        "wf_banner_found_border",
        "wf_banner_missing_bg",
        "wf_banner_missing_border",
        "wf_minimap_bg",
        "wf_minimap_canvas_bg",
        "wf_minimap_frame",
        "wf_minimap_view_border",
        "wf_search_bg",
        "wf_search_border",
        "wf_search_accent",
        "wf_search_text",
        "wf_search_muted",
        "wf_mention_bg",
        "wf_mention_border",
        "wf_save_ok",
        "wf_save_saving",
        "wf_save_error_bg",
        "wf_save_error_fg",
        "wf_save_error_border",
    }
    missing = required - dark_wf
    assert not missing, f"Missing required wf_* tokens: {missing}"
    for k in dark_wf:
        assert isinstance(_DARK[k], str) and _DARK[k].strip()
        assert isinstance(_LIGHT[k], str) and _LIGHT[k].strip()


def test_view_focus_out_and_hide_clear_interaction_state():
    app = QApplication.instance() or QApplication([])
    scene = QGraphicsScene(-500, -500, 1000, 1000)
    view = _WorkflowGraphicsView(scene)
    view.resize(600, 400)
    view.set_tool("select")

    step = StepNodeItem({"id": "st-1", "step_kind": "design", "title": "Design", "x": 20, "y": 20})
    scene.addItem(step)

    # Simulate Alt-Tab mid-pan, mid-wire, mid-drop over step
    view._space_held = True
    view._mid_panning = True
    view._wire_active = True
    view._wire_fixed_node = step
    view._wire_reconnect_edge_id = "e-1"
    view._drop_active = True
    view._step_drop_target = step
    step.set_drop_hover(True)

    view.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.ActiveWindowFocusReason))
    app.processEvents()

    assert view._space_held is False
    assert view._mid_panning is False
    assert view._wire_active is False
    assert view._wire_fixed_node is None
    assert view._wire_reconnect_edge_id == ""
    assert view._drop_active is False
    assert view._step_drop_target is None
    assert step._drop_hover is False
    assert view.dragMode() == view.DragMode.RubberBandDrag

    # Simulate hideEvent with a deleted C++ step target
    class _DeadTarget:
        def set_drop_hover(self, _on: bool) -> None:
            raise RuntimeError("Internal C++ object already deleted")

    view._space_held = True
    view._mid_panning = True
    view._drop_active = True
    view._step_drop_target = _DeadTarget()
    view.hideEvent(QHideEvent())
    assert view._space_held is False
    assert view._mid_panning is False
    assert view._drop_active is False
    assert view._step_drop_target is None


def test_search_bar_no_matches_empty_state_and_theme():
    app = QApplication.instance() or QApplication([])
    from PySide6.QtWidgets import QWidget

    host = QWidget()
    host.resize(500, 400)
    host.show()
    bar = WorkflowSearchBar(host)
    bar.apply_theme("dark", theme_colors("dark"))

    data = [
        {"kind": "node", "id": "n1", "kind_label": "File", "icon": "file", "color": "#4FC1FF", "title": "cover.cdr", "detail": "Done"}
    ]
    bar.set_search_provider(lambda q: [r for r in data if q.lower() in r["title"].lower()])
    emitted: list[tuple[str, str]] = []
    bar.result_activated.connect(lambda k, i: emitted.append((k, i)))

    bar.open_bar()
    bar.edit.setText("nonexistent_xyz")
    app.processEvents()

    assert bar.results.isVisible()
    assert bar.results.count() == 1
    empty_it = bar.results.item(0)
    assert "No matches for 'nonexistent_xyz'" in empty_it.text()
    assert empty_it.flags() == Qt.ItemFlag.NoItemFlags
    assert bar.count_lbl.text() == "0"

    # Activating the empty row must not emit result_activated
    bar._activate_current()
    assert emitted == []

    # Switching back to a matching query replaces empty row cleanly
    bar.edit.setText("cover")
    app.processEvents()
    assert bar.results.count() == 1
    assert bar.results.item(0).text().startswith("cover.cdr")
    assert bar.count_lbl.text() == "1"

    # Light mode theme applies wf_search_* tokens
    light = theme_colors("light")
    bar.apply_theme("light", light)
    assert light["wf_search_bg"] in bar.styleSheet()
    assert light["wf_search_muted"] in bar.styleSheet()
    host.close()


def test_canvas_apply_theme_and_save_pill_states(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, _store, _ws, f1 = _make_window(tmp_path, theme="dark_modern")
    try:
        win.workspace_inspector.workflow_btn.click()
        app.processEvents()
        wc = win._workflow_canvas
        assert wc is not None

        # Default save pill state (before dirty edits)
        assert wc.save_state() == "saved"
        assert "Saved" in wc.wf_save_pill.text()

        wc.add_files([f1], scene_pos=QPointF(160, 160))
        wc.add_step_node("design", scene_pos=QPointF(420, 160))
        app.processEvents()

        # Saving state
        wc.set_save_state("saving")
        assert wc.save_state() == "saving"
        assert "Saving" in wc.wf_save_pill.text()

        # Error state
        wc.set_save_state("error", "Disk full")
        assert wc.save_state() == "error"
        assert "Retry" in wc.wf_save_pill.text()
        assert "Disk full" in wc.wf_save_pill.toolTip()

        # Switch to Light mode and verify wf_* propagation
        app.setPalette(build_palette("light"))
        wc.apply_theme()
        app.processEvents()
        light = theme_colors("light")
        assert wc.view._colors["wf_canvas_bg"] == light["wf_canvas_bg"]
        assert wc.minimap.canvas._colors["wf_minimap_canvas_bg"] == light["wf_minimap_canvas_bg"]
        assert light["wf_save_error_bg"] in wc.wf_save_pill.styleSheet()
        assert light["wf_search_bg"] in wc.search_bar.styleSheet()
        for it in wc._nodes_by_id.values():
            assert it._colors["wf_node_bg"] == light["wf_node_bg"]

        # Return to Saved in Dark mode
        app.setPalette(build_palette("dark"))
        wc.apply_theme()
        wc.set_save_state("saved")
        dark = theme_colors("dark")
        assert wc.view._colors["wf_canvas_bg"] == dark["wf_canvas_bg"]
        assert dark["wf_save_ok"] in wc.wf_save_pill.styleSheet()
    finally:
        win.close()
        app.processEvents()


def test_workflow_screenshots_clean_toolbar_and_search_dismiss(tmp_path: Path) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QColor, QImage, QMouseEvent

    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "card.png"
    img = QImage(64, 64, QImage.Format.Format_ARGB32)
    img.fill(QColor("#3B82F6"))
    img.save(str(f1), "PNG")

    dp = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(dp["db_path"], lib)
    store.add_workspace_file(f1)
    store.add_workspace_screenshot(
        dp["media_dir"],
        f1.read_bytes(),
        title="Pasted Canvas Ref",
        width_px=64,
        height_px=64,
    )
    win = MainWindow(cfg, dp, store)
    win.show()
    app.processEvents()
    try:
        win._open_workflow_canvas()
        app.processEvents()
        wc = win._workflow_canvas

        # 1. Both file and pasted screenshot appear in Workflow's left Workspace list
        labels = [wc.ws_source_list.item(i).text() for i in range(wc.ws_source_list.count())]
        assert "card.png" in labels
        assert "Pasted Canvas Ref" in labels

        # 2. Clutter removed & icon-first toolbar buttons
        assert wc.mapping_pill.isHidden() is True
        assert wc.wf_save_pill.isHidden() is True
        assert wc.select_btn.text() == ""
        assert wc.pan_btn.text() == ""
        assert wc.add_btn.text() == ""
        assert wc.arrange_btn.text() == ""
        assert wc.snap_btn.text() == ""
        assert wc.auto_arrange_btn.text() == ""
        assert wc.export_btn.text() == ""
        assert wc.done_btn.text() == "Done"

        # Status bar text no longer includes "Mapping only"
        hints: list[str] = []
        wc.status_hint.connect(hints.append)
        wc._emit_status_hint()
        assert hints and "mapping only" not in hints[-1].lower()

        # 3. Search button toggles open/closed and clicking outside closes Search bar
        wc.search_btn.click()
        app.processEvents()
        assert wc.search_bar.isVisible() is True
        assert wc.search_btn.isChecked() is True

        wc.search_btn.click()
        app.processEvents()
        assert wc.search_bar.isVisible() is False
        assert wc.search_btn.isChecked() is False

        wc.search_btn.click()
        app.processEvents()
        assert wc.search_bar.isVisible() is True
        click_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        wc.eventFilter(wc.view.viewport(), click_ev)
        app.processEvents()
        assert wc.search_bar.isVisible() is False
        assert wc.search_btn.isChecked() is False
    finally:
        win.close()
        app.processEvents()
