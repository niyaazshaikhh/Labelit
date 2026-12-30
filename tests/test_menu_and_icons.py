"""Tests for the standard Windows menu bar, dynamic enable/disable, and no bottom More/Settings."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton, QToolBar

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def test_standard_menu_bar_and_no_toolbar_or_bottom_more_settings(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    sample = lib / "cover.cdr"
    sample.write_bytes(b"synthetic")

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

    # No button toolbar anywhere
    assert win.findChildren(QToolBar) == []

    # Exact 7 standard menus (excluding the icon-only Home layout action at index 0)
    titles = [a.text().replace("&", "") for a in win.menuBar().actions() if a.menu() is not None]
    assert titles == ["File", "Edit", "View", "Go", "Annotate", "Tools", "Help"]

    # More and Settings buttons removed from left panel; Save Prompt button stays!
    btn_texts = [b.text() for b in win.findChildren(QPushButton)]
    assert not any(t.startswith("More") for t in btn_texts)
    assert "Settings" not in btn_texts
    assert sum(1 for t in btn_texts if t == "References") == 1
    assert sum(1 for t in btn_texts if t == "Resources") == 1
    assert win.workspace_inspector.export_refs_btn.toolTip() == "Export with References"
    assert win.workspace_inspector.export_res_btn.toolTip() == "Export with Resources"

    # Dynamic enable/disable: Annotate tools disabled when NOT editing; context-aware zoom stays enabled
    win._update_file_menu_state()
    win._update_view_menu_state()
    win._update_annotate_menu_state()
    assert not win.act_save_prompt.isEnabled()  # Workspace is empty
    assert win.act_zoom_in.isEnabled()
    assert not win.annotate_tool_actions["arrow"].isEnabled()
    assert not win.act_clear_crop.isEnabled()

    # Check File menu Save Prompt enables once an item is in Workspace
    store.add_workspace_file(sample)
    win._update_file_menu_state()
    assert win.act_save_prompt.isEnabled()

    # Check panel toggle actions hide/show cleanly + dynamic View menu labels & states
    win._update_view_menu_state()
    assert win.act_toggle_folders.text() == "Hide Folders Panel"
    assert win.act_home_layout.isEnabled() is False
    assert "Dark Modern" in win.menu_theme.title()

    win.act_toggle_folders.setChecked(False)
    assert win.left_panel.isHidden()
    win._update_view_menu_state()
    assert win.act_toggle_folders.text() == "Show Folders Panel"
    assert win.act_home_layout.isEnabled() is True

    win.act_toggle_folders.setChecked(True)
    assert not win.left_panel.isHidden()

    # Switching view mode updates ✓ marker cleanly
    win.explorer.set_view_mode("list")
    win._update_view_menu_state()
    assert win.act_view_list.text().startswith("✓")
    assert not win.act_view_thumbs.text().startswith("✓")

    # Entering Workflow Canvas updates Zoom labels & disables List/Thumbnails/Sort
    win._open_workflow_canvas()
    app.processEvents()
    win._update_view_menu_state()
    assert "Canvas" in win.act_zoom_in.text()
    assert win.act_zoom_fit.text() == "Fit Workflow"
    assert win.act_view_list.isEnabled() is False
    assert win.menu_sort.isEnabled() is False
    assert win.act_home_layout.isEnabled() is True
    win.return_to_files()
    app.processEvents()

    win.close()
    app.processEvents()


def test_bundled_lucide_icons_load_offline_and_license_present() -> None:
    from app.ui.icons import ICONS_DIR, lucide_icon, lucide_pixmap

    app = QApplication.instance() or QApplication([])
    assert (ICONS_DIR / "LICENSE").is_file()
    license_text = (ICONS_DIR / "LICENSE").read_text(encoding="utf-8")
    assert "ISC" in license_text

    required = [
        "folder", "house", "layers", "file-image", "file-text", "file-code",
        "circle", "clock", "circle-check", "save", "clipboard-paste", "trash",
        "list", "layout-grid", "arrow-left", "arrow-right", "arrow-up", "refresh-cw",
        "mouse-pointer-2", "hand", "square", "pentagon", "minus", "move-up-right",
        "pen-tool", "highlighter", "hash", "type", "droplets", "crop", "palette",
    ]
    for name in required:
        icon = lucide_icon(name, color="#CCCCCC", size=16)
        assert not icon.isNull(), f"Missing/invalid Lucide icon: {name}"
    assert not lucide_pixmap("inbox", color="#8B8B8B", size=24).isNull()
    app.processEvents()


def test_about_wordmark_font() -> None:
    from unittest.mock import patch

    from PySide6.QtGui import QRawFont
    from PySide6.QtWidgets import QLabel, QWidget

    from app.ui.dialog_base import StyledDialog
    from app.ui.theme import build_stylesheet

    app = QApplication.instance() or QApplication([])
    parent = QWidget()

    def inspect_about(dlg: StyledDialog) -> int:
        assert dlg.windowTitle() == "About Labelit"
        dlg.setStyleSheet(build_stylesheet("dark"))
        dlg.ensurePolished()
        title = dlg.header_frame.findChild(QLabel, "dlgTitle")
        assert title.text() == "Labelit"
        font = QRawFont.fromFont(title.font())
        assert font.familyName() == "Labelit Fold"
        assert all(font.glyphIndexesForString("Labelit LABELIT labelit"))
        return 0

    with patch.object(StyledDialog, "exec", inspect_about):
        MainWindow._show_about(parent)
    parent.close()
    app.processEvents()


def test_app_icon_assets_and_window_icon_load() -> None:
    from PIL import Image

    from app.ui.icons import APP_ICON_ICO, APP_ICON_SVG, app_window_icon

    app = QApplication.instance() or QApplication([])
    assert APP_ICON_SVG.is_file()
    assert APP_ICON_ICO.is_file()
    with Image.open(APP_ICON_ICO) as im:
        sizes = im.info.get("sizes") or set()
        assert (16, 16) in sizes and (32, 32) in sizes and (256, 256) in sizes
    ic = app_window_icon()
    assert not ic.isNull()
    assert not ic.pixmap(32, 32).isNull()
    app.processEvents()


def test_all_menus_are_dynamic_contextual_and_meaningful(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    sub = lib / "Projects"
    sub.mkdir(parents=True)
    img = sub / "hero.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws2 = store.create_workspace("Design Sprint", is_temp=False)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    # Tooltips enabled across all menus
    for m in (
        win.menu_file,
        win.menu_workspace,
        win.menu_edit,
        win.menu_view,
        win.menu_go,
        win.menu_go_workspaces,
        win.menu_annotate,
        win.menu_tools,
        win.menu_help,
    ):
        assert m.toolTipsVisible() is True

    # File menu rail toggle verb reflects real state
    win.workspace.set_sidebar_visible(True)
    win._update_file_menu_state()
    assert win.act_ws_toggle_list.text() == "Collapse Workspace Rail"
    win.workspace.set_sidebar_visible(False)
    win._update_file_menu_state()
    assert win.act_ws_toggle_list.text() == "Expand Workspace Rail"

    # Edit menu Paste reflects real clipboard state (no longer hardcoded True!)
    cb = QApplication.clipboard()
    cb.clear()
    app.processEvents()
    win._update_edit_menu_state()
    assert win.act_paste.isEnabled() is False
    assert win.act_redo.isEnabled() is False
    assert win.act_find.text() in ("Find All Files", "Filter This Folder", "Filter Folders", "Filter Workspace")

    # Clipboard text enables Paste
    cb.setText("hello")
    app.processEvents()
    win._update_edit_menu_state()
    assert win.act_paste.isEnabled() is True
    cb.clear()

    # Go menu at Library Home disables Home, navigating into subfolder enables Up & Back
    win.explorer.navigate_to(lib)
    app.processEvents()
    win._update_go_menu_state()
    assert win.act_go_home.isEnabled() is False

    win.explorer.navigate_to(sub)
    app.processEvents()
    win._update_go_menu_state()
    assert win.act_go_home.isEnabled() is True
    assert win.act_go_up.isEnabled() is True
    assert win.act_go_up.text() == "Up to LIB"
    assert win.act_go_back.isEnabled() is True
    assert "LIB" in win.act_go_back.text()

    # Go > Switch Workspace submenu lists workspaces with active checkmark
    win._populate_go_workspaces_menu()
    ws_texts = [a.text() for a in win.menu_go_workspaces.actions()]
    assert any(t.startswith("✓ ") for t in ws_texts)
    assert any(ws2["name"] in t for t in ws_texts)

    # Tools menu highlights active view dynamically
    win._switch_center_view(1)
    app.processEvents()
    win._update_tools_menu_state()
    assert win.act_jobs.text() == "✓ Jobs && Groups"
    assert win.act_links.text() == "Links && Mentions"
    win._update_go_menu_state()
    assert win.act_go_back.isEnabled() is True
    assert win.act_go_back.text() == "Back to Files"
    assert win.act_go_up.isEnabled() is False
    win._update_file_menu_state()
    assert win.act_save_prompt.text() == "Save Job"
    assert win.act_save_prompt.isEnabled() is True

    # Workflow Canvas highlights Tools > Workflow Canvas and updates File > Save
    win._open_workflow_canvas()
    app.processEvents()
    win._update_tools_menu_state()
    assert win.act_tools_workflow.text() == "✓ Workflow Canvas"
    assert win.act_jobs.text() == "Jobs && Groups"
    win._update_file_menu_state()
    assert win.act_save_prompt.text() == "Save Workflow"
    assert win.act_save_prompt.isEnabled() is True
    win._update_edit_menu_state()
    assert win.act_find.text() == "Find in Canvas"

    # Returning to Files restores clean non-prefixed Tools labels
    win.return_to_files()
    app.processEvents()
    win._update_tools_menu_state()
    assert win.act_tools_workflow.text() == "Workflow Canvas"
    assert win.act_jobs.text() == "Jobs && Groups"

    win.close()
    app.processEvents()
