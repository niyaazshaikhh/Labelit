"""Tests for VS Code app-wide shortcuts, Quick Open, CorelDRAW 2022 editor, and Open Job in Workspace."""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.quick_open_dialog import QuickOpenDialog
from app.ui.shortcuts import (
    DEFAULT_SHORTCUTS,
    effective_shortcut,
    find_shortcut_conflicts,
)
from app.ui.shortcuts_dialog import KeyboardShortcutsDialog


def _png_bytes() -> bytes:
    img = Image.new("RGB", (120, 80), (40, 110, 190))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_shortcut_registry_conflicts_and_overrides(tmp_path: Path) -> None:
    # Default VS Code & CorelDRAW mappings have zero unexpected conflicts
    for sdef in DEFAULT_SHORTCUTS:
        confs = find_shortcut_conflicts(sdef.action_id, sdef.default_key, {})
        assert confs == [], f"Unexpected default conflict for {sdef.action_id}: {confs}"

    # Intentionally colliding two editor tools reports conflict
    ov = {"ed_tool_line": "F6"}  # same as Rectangle F6
    confs = find_shortcut_conflicts("ed_tool_line", "F6", ov)
    assert any(c.action_id == "ed_tool_rect" for c in confs)

    # Intentional F5 scoped override (Refresh vs Freehand) is allowed
    assert find_shortcut_conflicts("refresh_folder", "F5", {}) == []
    assert find_shortcut_conflicts("ed_tool_freehand", "F5", {}) == []

    # Overrides persist cleanly in AppConfig
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(shortcut_overrides={"quick_open": "Ctrl+Shift+O"})
    cfg.save(data_paths["root"])
    reloaded = AppConfig.load(data_paths["root"])
    assert effective_shortcut("quick_open", reloaded.shortcut_overrides) == "Ctrl+Shift+O"


def test_shortcuts_dialog_search_conflict_and_reset() -> None:
    app = QApplication.instance() or QApplication([])
    dlg = KeyboardShortcutsDialog({})
    dlg.search_edit.setText("ellipse")
    app.processEvents()
    assert dlg.table.rowCount() == 1
    assert "Ellipse" in dlg.table.item(0, 1).text()

    dlg.search_edit.clear()
    app.processEvents()
    # Set conflicting override via edit & verify banner appears
    dlg._overrides["ed_tool_line"] = "F6"
    dlg._refresh_conflict_status()
    assert not dlg.conflict_banner.isHidden()

    # Reset all clears overrides and conflict banner
    dlg._reset_all()
    assert dlg.get_overrides() == {}
    assert dlg.conflict_banner.isHidden()
    dlg.close()
    app.processEvents()


def test_vscode_shortcuts_quick_open_and_open_job_in_workspace(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    d1 = lib / "A"
    d2 = lib / "B"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    f1 = d1 / "alpha.cdr"
    f2 = d2 / "beta.cdr"
    f1.write_bytes(b"alpha-bytes")
    f2.write_bytes(b"beta-bytes")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(d1),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    try:
        # VS Code default shortcuts bound
        assert win.act_commands.shortcut() == QKeySequence("Ctrl+Shift+P")
        assert win.act_quick_open.shortcut() == QKeySequence("Ctrl+P")
        assert win.act_toggle_folders.shortcut() == QKeySequence("Ctrl+B")
        assert win.act_settings.shortcut() == QKeySequence("Ctrl+,")
        assert win.statusBar().height() <= 24

        # Live rebind works without restart
        win.config.shortcut_overrides["command_palette"] = "Ctrl+Shift+K"
        win.apply_shortcuts()
        assert win.act_commands.shortcut() == QKeySequence("Ctrl+Shift+K")

        # Quick Open finds files & workspaces
        ws2 = store.create_workspace("Promo Set")
        store.get_or_register_file(f1)
        store.get_or_register_file(f2)
        qo = QuickOpenDialog(store, str(d1))
        qo._reload("Promo Set")
        assert qo.list_widget.count() >= 1
        assert qo.list_widget.item(0).data(Qt.ItemDataRole.UserRole) == ("workspace", ws2["id"])
        qo._reload("beta.cdr")
        assert qo.list_widget.count() >= 1
        assert qo.list_widget.item(0).data(Qt.ItemDataRole.UserRole)[0] == "file_path"
        qo.close()

        # Open Job in Workspace creates a workspace containing all job files
        job = store.create_group("Summer Cover", kind="job")
        store.add_files_to_group(job["id"], [f1, f2])
        win.open_job_in_workspace(job["id"])
        app.processEvents()
        active_ws = store.get_workspace(win.workspace.active_workspace_id())
        assert "Summer Cover" in active_ws["name"]
        ws_names = {it["name"] for it in store.list_workspace_items(active_ws["id"])}
        assert ws_names == {"alpha.cdr", "beta.cdr"}
    finally:
        win.close()
        app.processEvents()


def test_coreldraw_editor_shortcuts_and_typing_guard(tmp_path: Path) -> None:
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
    shot = store.add_workspace_screenshot(data_paths["media_dir"], _png_bytes(), title="Editor Test")
    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    try:
        # Open screenshot in full-screen CorelDRAW-style editor
        win._open_image_editor("screenshot", shot["item_id"])
        app.processEvents()
        assert win.is_editor_active() is True
        # Global F5 Refresh is disabled while editing so F5 Freehand works cleanly
        assert win.act_refresh.isEnabled() is False

        ed = win.shot_editor
        ed.canvas.setFocus()
        app.processEvents()

        def press(key: Qt.Key, mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier, text: str = "") -> None:
            ev = QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text)
            app.sendEvent(ed.canvas, ev)
            app.processEvents()

        # CorelDRAW tool keys
        press(Qt.Key.Key_F6)
        assert ed.canvas._active_tool == "rect"
        press(Qt.Key.Key_F7)
        assert ed.canvas._active_tool == "ellipse"
        press(Qt.Key.Key_F8)
        assert ed.canvas._active_tool == "text"
        press(Qt.Key.Key_F5)
        assert ed.canvas._active_tool == "freehand"
        press(Qt.Key.Key_Y)
        assert ed.canvas._active_tool == "polygon"
        press(Qt.Key.Key_H)
        assert ed.canvas._active_tool == "pan"
        press(Qt.Key.Key_Z)
        assert ed.canvas._active_tool == "zoom"
        press(Qt.Key.Key_A)
        assert ed.canvas._active_tool == "arrow"
        # Space toggles Select <-> previous tool
        press(Qt.Key.Key_Space, text=" ")
        assert ed.canvas._active_tool == "select"
        press(Qt.Key.Key_Space, text=" ")
        assert ed.canvas._active_tool == "arrow"

        # Typing guard: pressing H inside title box MUST NOT switch tool
        ed.item_title_edit.setFocus()
        app.processEvents()
        ev_h = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_H, Qt.KeyboardModifier.NoModifier, "h")
        app.sendEvent(ed.item_title_edit, ev_h)
        app.processEvents()
        assert ed.canvas._active_tool == "arrow"

        # Esc cancels in-progress polygon first without closing editor
        ed.canvas.setFocus()
        ed.canvas._polygon_pts = [[10, 10], [40, 40]]
        press(Qt.Key.Key_Escape)
        assert ed.canvas._polygon_pts == []
        assert win.is_editor_active() is True

        # Exit editor restores F5 Refresh
        win.return_to_files()
        app.processEvents()
        assert win.is_editor_active() is False
        assert win.act_refresh.isEnabled() is True
    finally:
        win.close()
        app.processEvents()
