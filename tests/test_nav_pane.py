"""Tests for Windows Explorer-style navigation pane (Quick Access, This PC, Network, Linux — no Home/Gallery)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import WindowsIconService
from app.services.win_nav import (
    CLSID_GALLERY,
    CLSID_HOME,
    CLSID_LINUX,
    CLSID_NETWORK,
    CLSID_THIS_PC,
    get_local_and_mapped_drives,
    get_virtual_shell_icon,
)
from app.ui.main_window import MainWindow
from app.ui.nav_pane import ExplorerNavPane


def test_virtual_shell_icons_and_drives_load() -> None:
    app = QApplication.instance() or QApplication([])
    for clsid in (CLSID_HOME, CLSID_GALLERY, CLSID_THIS_PC, CLSID_NETWORK, CLSID_LINUX):
        ic = get_virtual_shell_icon(clsid, size=20)
        assert not ic.isNull(), f"Expected real Windows icon for {clsid}"
    drives = get_local_and_mapped_drives()
    assert len(drives) >= 1
    app.processEvents()


def test_nav_pane_structure_order_and_wsl_visibility(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    pin_a = tmp_path / "PinA"
    pin_b = tmp_path / "PinB"
    freq_c = tmp_path / "Labelit"
    for d in (pin_a, pin_b, freq_c):
        d.mkdir()

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path))
    # Simulate async load with pinned folders, a duplicate entry, a frequent (unpinned) folder, + WSL
    nav._on_async_loaded(
        [
            {"name": "Synth Pin A", "path": str(pin_a), "pinned": True},
            {"name": "Synth Pin A Dup", "path": str(pin_a), "pinned": True},
            {"name": "Synth Pin B", "path": str(pin_b), "pinned": True},
            {"name": "Labelit", "path": str(freq_c), "pinned": False},
        ],
        ["Ubuntu"],
    )
    labels = [nav.tree.topLevelItem(i).text(0) for i in range(nav.tree.topLevelItemCount())]
    assert "Home" not in labels
    assert "Gallery" not in labels
    assert labels[0] == "Synth Pin A"
    assert labels[1] == "Synth Pin B"
    assert labels[2] == "Labelit"
    assert "Synth Pin A Dup" not in labels  # never list any folder twice
    assert "This PC" in labels
    assert "Network" in labels
    assert "Linux" in labels
    assert labels.index("This PC") < labels.index("Network") < labels.index("Linux")

    # Right-click pin state reflects true pinned status (frequent folder is NOT marked pinned)
    assert nav._is_pinned(str(pin_a)) is True
    assert nav._is_pinned(str(freq_c)) is False

    # When Windows pins Labelit, _on_async_loaded updates pinned state immediately
    nav._on_async_loaded(
        [
            {"name": "Synth Pin A", "path": str(pin_a), "pinned": True},
            {"name": "Synth Pin B", "path": str(pin_b), "pinned": True},
            {"name": "Labelit", "path": str(freq_c), "pinned": True},
        ],
        ["Ubuntu"],
    )
    assert nav._is_pinned(str(freq_c)) is True

    # This PC must contain ONLY drives/devices (NO repeated Desktop/Downloads/Documents/Pictures/Music/Videos)
    pc_item = next(
        nav.tree.topLevelItem(i)
        for i in range(nav.tree.topLevelItemCount())
        if nav.tree.topLevelItem(i).text(0) == "This PC"
    )
    pc_children = [pc_item.child(j).text(0) for j in range(pc_item.childCount())]
    for forbidden in ("Desktop", "Downloads", "Documents", "Pictures", "Music", "Videos"):
        assert forbidden not in pc_children, f"{forbidden} should not be repeated under This PC"
    assert len(pc_children) >= 1

    # Every real node has a non-null icon
    for i in range(nav.tree.topLevelItemCount()):
        it = nav.tree.topLevelItem(i)
        if it.text(0).startswith("─"):
            continue
        assert not it.icon(0).isNull(), f"Missing icon for {it.text(0)}"

    # When WSL is absent, Linux node is hidden
    nav._on_async_loaded([], [])
    labels_no_wsl = [nav.tree.topLevelItem(i).text(0) for i in range(nav.tree.topLevelItemCount())]
    assert "Linux" not in labels_no_wsl
    nav._refresh_timer.stop()
    nav._pool.clear()
    nav._pool.waitForDone(2000)
    app.processEvents()


def test_main_window_hosts_nav_pane_and_navigates(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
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
    assert hasattr(win, "nav_pane")
    assert win.nav_pane.tree.topLevelItemCount() >= 4
    win.close()
    app.processEvents()


def test_home_and_gallery_last_folder_and_history_fall_back_safely(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    for legacy_val in (
        "Home",
        "Gallery",
        CLSID_HOME,
        CLSID_GALLERY,
    ):
        cfg = AppConfig(
            library_root=str(lib),
            auto_backup_on_close=False,
            last_folder=legacy_val,
            first_run_guide_shown=True,
        )
        store = DataStore(data_paths["db_path"], lib)
        win = MainWindow(cfg, data_paths, store)
        try:
            assert Path(win.explorer.current_folder) == lib.resolve()
            labels = [
                win.nav_pane.tree.topLevelItem(i).text(0)
                for i in range(win.nav_pane.tree.topLevelItemCount())
            ]
            assert "Home" not in labels
            assert "Gallery" not in labels
            # History entries referencing Home / Gallery fall back cleanly without error
            win._apply_history_entry({"kind": "home", "path": CLSID_HOME})
            assert Path(win.explorer.current_folder) == lib.resolve()
            win._apply_history_entry({"kind": "gallery", "path": CLSID_GALLERY})
            assert Path(win.explorer.current_folder) == lib.resolve()
            win._apply_history_entry({"kind": "folder", "path": "Gallery"})
            assert Path(win.explorer.current_folder) == lib.resolve()
            # Top-bar Home layout button still restores all panels
            win._toggle_folders_panel(False)
            win.home_layout_action.trigger()
            app.processEvents()
            assert not win.left_panel.isHidden()
        finally:
            win.close()
            app.processEvents()
            store.close()
