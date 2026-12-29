"""Tests for Workspace copy/cut/paste of file paths and wrapped note hint."""

from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_image(color: str = "#115599") -> QImage:
    img = QImage(48, 32, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    return img


def _make_win(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "front.cdr"
    f2 = lib / "back.cdr"
    f3 = lib / "sleeve.cdr"
    f1.write_bytes(b"front-bytes")
    f2.write_bytes(b"back-bytes")
    f3.write_bytes(b"sleeve-bytes")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark",
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    return win, store, lib, (f1, f2, f3)


def test_copy_cut_paste_files_duplicates_and_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, (f1, f2, f3) = _make_win(tmp_path)
    msgs: list[str] = []
    win.workspace.status_message.connect(msgs.append)
    win.explorer.status_message.connect(msgs.append)

    try:
        ws1_id = win.workspace.active_workspace_id()

        # 1. Select 2 files in Explorer and Copy via Explorer helper
        win.explorer.table.selectAll()
        app.processEvents()
        # Filter to our 3 files; select f1 and f2 explicitly
        win.explorer.table.clearSelection()
        selected_rows = []
        for r in range(win.explorer.table.rowCount()):
            it = win.explorer.table.item(r, 0)
            if it and Path(it.data(Qt.ItemDataRole.UserRole)).name in ("front.cdr", "back.cdr"):
                selected_rows.append(r)
        assert len(selected_rows) == 2
        for r in selected_rows:
            for c in range(win.explorer.table.columnCount()):
                win.explorer.table.item(r, c).setSelected(True)
        app.processEvents()

        copied = win.explorer.copy_selected_to_clipboard(is_cut=False)
        assert copied == 2
        assert win.workspace.paste_from_clipboard() is True
        app.processEvents()

        items = store.list_workspace_items(ws1_id)
        assert {it["name"] for it in items} == {"front.cdr", "back.cdr"}
        assert f1.read_bytes() == b"front-bytes"
        assert f2.read_bytes() == b"back-bytes"

        # 2. Pasting same files again skips duplicates and says they're already there
        msgs.clear()
        assert win.workspace.paste_from_clipboard() is True
        assert len(store.list_workspace_items(ws1_id)) == 2
        assert any("already in" in m for m in msgs)

        # 3. Simulated Windows Explorer CUT (CF_HDROP URLs + DROPEFFECT_MOVE = 2)
        mime_cut = QMimeData()
        mime_cut.setUrls([QUrl.fromLocalFile(str(f1)), QUrl.fromLocalFile(str(f3))])
        mime_cut.setData("Preferred DropEffect", struct.pack("<I", 2))
        app.clipboard().setMimeData(mime_cut)
        msgs.clear()
        assert win.workspace.paste_from_clipboard() is True
        app.processEvents()

        items = store.list_workspace_items(ws1_id)
        assert {it["name"] for it in items} == {"front.cdr", "back.cdr", "sleeve.cdr"}
        assert any("1 already in workspace" in m for m in msgs)
        # Originals must NEVER be moved or deleted!
        assert f1.is_file() and f1.read_bytes() == b"front-bytes"
        assert f3.is_file() and f3.read_bytes() == b"sleeve-bytes"

        # 4. Undo removes only sleeve.cdr (the newly added file), leaving front & back intact
        win._undo_last_edit()
        app.processEvents()
        items = store.list_workspace_items(ws1_id)
        assert {it["name"] for it in items} == {"front.cdr", "back.cdr"}
        assert f3.is_file() and f3.read_bytes() == b"sleeve-bytes"

        # 5. Copy from Workspace 1 card and paste into Workspace 2
        ws2 = store.create_workspace("Second WS")
        front_item = next(it for it in items if it["name"] == "front.cdr")
        assert win.workspace.copy_item_to_clipboard("file", front_item["item_id"]) is True
        win.workspace.switch_workspace(ws2["id"])
        app.processEvents()
        assert win.workspace.paste_from_clipboard() is True
        assert [it["name"] for it in store.list_workspace_items(ws2["id"])] == ["front.cdr"]

        # 6. App Cut treats cut as copy
        win.explorer.copy_selected_to_clipboard(is_cut=True)
        assert any("Cut treated as copy" in m for m in msgs)
        assert f1.is_file() and f2.is_file()
    finally:
        if app.platformName() == "offscreen":
            app.clipboard().clear()
        win.close()
        app.processEvents()
        store.close()


def test_screenshot_paste_textbox_paste_and_wrapped_hint(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win, store, _lib, _files = _make_win(tmp_path)

    try:
        ws_id = win.workspace.active_workspace_id()

        # Screenshot paste still works outside text boxes
        app.clipboard().setImage(_make_image("#225588"))
        win.explorer.table.setFocus()
        app.processEvents()
        win._on_paste_shortcut()
        app.processEvents()
        items = store.list_workspace_items(ws_id)
        assert len(items) == 1 and items[0]["item_type"] == "screenshot"

        # Inside the workspace note text box, Ctrl+V / paste pastes text ONCE (not screenshot!)
        ne = win.workspace_inspector.note_edit
        ne.clear()
        ne.setFocus()
        app.clipboard().setText("Hello tag note")
        app.processEvents()
        win._on_paste_shortcut()
        app.processEvents()
        assert ne.toPlainText() == "Hello tag note"
        # Screenshot count unchanged
        assert len(store.list_workspace_items(ws_id)) == 1

        # Also test clearing note preserves custom wrapped placeholder (Qt single-line disabled)
        ne.clear()
        app.processEvents()
        assert "Keep foil margin 2 mm clear" in ne.placeholderText()
        # Base QTextEdit.placeholderText must be empty so Qt doesn't paint clipped line 1
        from PySide6.QtWidgets import QTextEdit

        assert QTextEdit.placeholderText(ne) == ""
    finally:
        if app.platformName() == "offscreen":
            app.clipboard().clear()
        win.close()
        app.processEvents()
        store.close()
