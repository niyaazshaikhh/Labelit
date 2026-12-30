"""Tests for Phase 1 left EXPLORER sidebar: visual integrity, layout & active-path sync."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import WindowsIconService
from app.services.win_nav import format_drive_label, get_known_user_folders
from app.ui.main_window import _EXPLORER_DEFAULT_WIDTH, _EXPLORER_MAX_WIDTH, _EXPLORER_MIN_WIDTH, MainWindow
from app.ui.nav_pane import _ROLE_IS_CUSTOM_PIN, _ROLE_IS_KNOWN, _ROLE_KIND, _ROLE_PATH, ExplorerNavPane


def test_format_drive_label_normalizes_blank_prefixes() -> None:
    assert format_drive_label("C", 3, volume_name="") == "Local Disk (C:)"
    assert format_drive_label("D", 3, volume_name="DATA") == "DATA (D:)"
    assert format_drive_label("E", 2, volume_name="") == "Removable Disk (E:)"
    assert format_drive_label("F", 2, volume_name="USB") == "USB (F:)"
    assert (
        format_drive_label("X", 4, remote=r"\\192.0.2.1\share")
        == "share (192.0.2.1) (X:)"
    )
    assert format_drive_label("Z", 4, remote="") == "Network Drive (Z:)"


def test_dual_representation_active_path_sync_and_tooltips(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    long_name = "Sample-campaign-assets-for-navigation-long-folder-name"
    shared_dir = tmp_path / long_name
    sub_dir = shared_dir / "SubA"
    sub_dir.mkdir(parents=True)

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path))
    known_list = get_known_user_folders()
    qa_entries = []
    if known_list:
        qa_entries.append({"name": known_list[0]["name"], "path": known_list[0]["path"], "pinned": True})
    qa_entries.append({"name": long_name, "path": str(shared_dir), "pinned": True})

    nav._on_async_loaded(qa_entries, [])

    # Check known vs custom pin metadata and divider before This PC
    top_items = [nav.tree.topLevelItem(i) for i in range(nav.tree.topLevelItemCount())]
    kinds = [it.data(0, _ROLE_KIND) for it in top_items]
    assert "sep" in kinds
    assert kinds.index("sep") == kinds.index("this_pc") - 1

    qa_custom = next(it for it in top_items if it.text(0) == long_name)
    assert qa_custom.data(0, _ROLE_IS_CUSTOM_PIN) is True
    assert qa_custom.data(0, _ROLE_IS_KNOWN) is False
    assert long_name in qa_custom.toolTip(0)
    assert str(shared_dir) in qa_custom.toolTip(0)
    assert "Pinned" in qa_custom.toolTip(0)

    if known_list:
        qa_known = next(it for it in top_items if it.text(0) == known_list[0]["name"])
        assert qa_known.data(0, _ROLE_IS_KNOWN) is True
        assert qa_known.data(0, _ROLE_IS_CUSTOM_PIN) is False

    # Manually insert a second representation of the exact same folder under This PC
    pc_item = next(it for it in top_items if it.data(0, _ROLE_KIND) == "this_pc")
    pc_dup = nav._make_folder_item(
        pc_item,
        long_name,
        str(shared_dir),
        kind="folder",
        section="pc",
        expandable=True,
    )
    pc_item.setExpanded(True)

    # 1. External / breadcrumb navigation prefers the Quick Access entry
    nav.sync_to_path(str(shared_dir), source="external")
    assert nav.active_item() is qa_custom
    assert nav.active_section() == "qa"

    # 2. Navigating directly via the This PC entry highlights THAT entry as primary,
    #    and survives the echoed folder_changed -> sync_to_path(source="external") call.
    nav._on_item_clicked(pc_dup)
    assert nav.active_item() is pc_dup
    assert nav.active_section() == "pc"
    nav.sync_to_path(str(shared_dir), source="external")
    assert nav.active_item() is pc_dup
    assert nav.active_section() == "pc"

    # 3. Subsequent breadcrumb/external sync after navigating elsewhere returns to preferring QA
    nav.sync_to_path(str(tmp_path / "other-nonexistent-folder"), source="external")
    assert nav.active_item() is None
    nav.sync_to_path(str(shared_dir), source="external")
    assert nav.active_item() is qa_custom
    assert nav.active_section() == "qa"

    # 4. Reveal active expands ancestors and collapse_all collapses them
    pc_item.setExpanded(True)
    assert pc_item.isExpanded()
    nav.collapse_all()
    assert not pc_item.isExpanded()
    assert nav.reveal_active() is True
    assert nav.active_item() is qa_custom
    app.processEvents()


def test_explorer_header_splitter_clamp_reset_and_status_elision(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        splitter_sizes=[360, 700, 380],
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1400, 860)
    win.show()
    app.processEvents()
    try:
        # Quiet header buttons exist, hidden by opacity at rest, visible on hover
        hdr = win.explorer_header
        assert hdr.reveal_btn.toolTip()
        assert hdr.collapse_btn.toolTip()
        assert hdr.refresh_btn.toolTip()
        assert hdr.actions_opacity() == 0.0
        hdr.set_hovered(True)
        assert hdr.actions_opacity() == 1.0
        hdr.set_hovered(False)
        assert hdr.actions_opacity() == 0.0

        # Splitter clamps to [180, min(480, 40%)]
        assert win.left_panel.minimumWidth() == _EXPLORER_MIN_WIDTH
        handle = win.splitter.handle(1)
        assert handle.cursor().shape() == Qt.CursorShape.SplitHCursor
        win.splitter.setSizes([700, 360, 340])
        win._clamp_explorer_width()
        app.processEvents()
        assert win.splitter.sizes()[0] <= _EXPLORER_MAX_WIDTH

        # On a narrower window (1000px), 40% = 400px < 480px
        win.resize(1000, 760)
        app.processEvents()
        assert win.left_panel.maximumWidth() <= 400
        assert win.splitter.sizes()[0] <= 400

        # Double-click on handle(1) resets left panel width to default & persists
        win.resize(1400, 860)
        app.processEvents()
        win.splitter.setSizes([380, 650, 370])
        app.processEvents()
        dbl = QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            QPointF(2, 10),
            QPointF(2, 10),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.splitter.handle(1).mouseDoubleClickEvent(dbl)
        app.processEvents()
        assert abs(win.splitter.sizes()[0] - _EXPLORER_DEFAULT_WIDTH) <= 4
        reloaded = AppConfig.load(data_paths["root"])
        assert reloaded.splitter_sizes is not None
        assert abs(reloaded.splitter_sizes[0] - _EXPLORER_DEFAULT_WIDTH) <= 4

        # Status bar long recovery notice elides safely with full tooltip & no height blowout
        long_msg = "Previous session did not close cleanly — database recovered automatically."
        win._show_temp_message(long_msg, ms=5000)
        app.processEvents()
        assert win.status_msg_label.isVisible()
        assert not win.count_label.isVisible()
        assert win.status_msg_label.fullText() == long_msg
        assert win.status_msg_label.toolTip() == long_msg
        assert win.statusBar().height() <= 28
        # Quiet status bar: 'Saved' and 'Offline' stay hidden at rest; error state still reveals Retry
        assert not win.autosave_label.isVisible()
        assert not win.offline_row.isVisible()
        win._on_inspector_save_state_changed("error", "Save failed — Retry")
        app.processEvents()
        assert win.autosave_label.isVisible()
        win._on_inspector_save_state_changed("saved", "Saved")
        app.processEvents()
        assert not win.autosave_label.isVisible()

        # Bottom-edge safety: nav pane reserves bottom padding so rows never collide with status bar
        assert win.nav_pane.layout().contentsMargins().bottom() >= 8

        # Sanitizer clamps oversized left widths cleanly
        sanitized = MainWindow._sanitize_splitter_sizes([620, 480, 340])
        assert sanitized[0] == _EXPLORER_MAX_WIDTH
    finally:
        win.close()
        app.processEvents()
        store.close()
