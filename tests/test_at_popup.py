"""Tests for clean, workspace-scoped @ suggestion popup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _make_png(path: Path, color: str = "#2266AA") -> bytes:
    img = QImage(40, 30, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path.read_bytes()


def _make_env(tmp_path: Path):
    lib = tmp_path / "library"
    (lib / "ClientA").mkdir(parents=True)
    (lib / "ClientB").mkdir(parents=True)
    (lib / "2024" / "Shared").mkdir(parents=True)
    (lib / "2025" / "Shared").mkdir(parents=True)
    (lib / "OtherWS").mkdir(parents=True)

    f_logo_a = lib / "ClientA" / "logo.cdr"
    f_logo_b = lib / "ClientB" / "logo.cdr"
    f_back = lib / "ClientA" / "back_cover.cdr"
    f_other = lib / "OtherWS" / "outside_archive.cdr"
    for p in (f_logo_a, f_logo_b, f_back, f_other):
        p.write_bytes(b"synthetic")

    png_bytes = _make_png(tmp_path / "shot.png")
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
        theme="dark",
    )
    store = DataStore(data_paths["db_path"], lib)
    return cfg, data_paths, store, lib, f_logo_a, f_logo_b, f_back, f_other, png_bytes


def test_at_popup_clean_rows_duplicates_and_scope(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    cfg, data_paths, store, _lib, f_logo_a, f_logo_b, f_back, f_other, png_bytes = _make_env(tmp_path)

    ws1_id = store.get_active_workspace_id()
    r_a = store.add_workspace_file(f_logo_a, workspace_id=ws1_id)
    r_b = store.add_workspace_file(f_logo_b, workspace_id=ws1_id)
    r_back = store.add_workspace_file(f_back, workspace_id=ws1_id)
    # Give brand + note to verify neither leaks into popup row text
    store.save_file_labels(r_back["item_id"], client_brand="ApexBrand", note="Long secret note text")
    store.add_workspace_screenshot(
        data_paths["media_dir"], png_bytes, title="Collar Shot", workspace_id=ws1_id
    )

    # Add a file to a SECOND workspace — must NOT appear in WS1 popup
    ws2 = store.create_workspace("Other Workspace")
    store.add_workspace_file(f_other, workspace_id=ws2["id"])
    store.set_active_workspace(ws1_id)

    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    app.processEvents()

    try:
        ne = win.workspace_inspector.note_edit
        ne.setFocus()
        app.sendEvent(ne, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_At, Qt.KeyboardModifier.ShiftModifier, "@"))
        app.processEvents()

        popup = ne._popup
        assert popup.isVisible()
        rows = [popup.item(i).text() for i in range(popup.count())]
        # Inspector Phase 3 prioritizes active workspace items, then other workspaces, then recent library files
        assert len(rows) == 6
        assert rows[:4] == [
            "back_cover.cdr",
            "Collar Shot",
            "logo.cdr (ClientA)",
            "logo.cdr (ClientB)",
        ]
        assert rows[4:] == ["Other Workspace", "outside_archive.cdr"]
        # No extra decorations anywhere
        joined = " | ".join(rows)
        for forbidden in ("[Workspace]", "Workspace image", "ApexBrand", "Long secret", "—"):
            assert forbidden not in joined

        # Every row has a small non-null icon
        for i in range(popup.count()):
            assert not popup.item(i).icon().isNull()

        # Popup hugs its rows tightly (compact row height, not bloated) and stays inside window
        assert popup.height() <= 185
        win_tl = win.mapToGlobal(QPoint(0, 0))
        win_br = win.mapToGlobal(QPoint(win.width(), win.height()))
        pg = popup.frameGeometry()
        assert pg.left() >= win_tl.x()
        assert pg.top() >= win_tl.y()
        assert pg.right() <= win_br.x()
        assert pg.bottom() <= win_br.y()

        # Selecting a duplicate inserts clean @name (Folder) and survives reload
        row_a = rows.index("logo.cdr (ClientA)")
        popup.setCurrentRow(row_a)
        ne._on_popup_item_clicked(popup.item(row_a))
        app.processEvents()
        assert not popup.isVisible()
        assert ne.toPlainText().strip() == "@logo.cdr (ClientA)"
        canonical = ne.get_canonical_note()
        assert r_a["item_id"] in canonical
        ne.set_canonical_note(canonical)
        assert ne.toPlainText().strip() == "@logo.cdr (ClientA)"

        # Selecting a screenshot inserts just its title
        ne.moveCursor(ne.textCursor().MoveOperation.End)
        app.sendEvent(ne, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_At, Qt.KeyboardModifier.ShiftModifier, "@"))
        app.processEvents()
        shot_idx = [popup.item(i).text() for i in range(popup.count())].index("Collar Shot")
        ne._on_popup_item_clicked(popup.item(shot_idx))
        app.processEvents()
        assert "@Collar Shot" in ne.toPlainText()
        assert "Workspace image" not in ne.toPlainText()
        assert r_b["item_id"] not in canonical
    finally:
        win.close()
        app.processEvents()
        store.close()


def test_at_popup_nested_folder_collision_and_scroll_clamping(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    cfg, data_paths, store, lib, _fa, _fb, _fc, _fd, _png = _make_env(tmp_path)

    ws_id = store.get_active_workspace_id()
    f1 = lib / "2024" / "Shared" / "dup.cdr"
    f2 = lib / "2025" / "Shared" / "dup.cdr"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    store.add_workspace_file(f1, workspace_id=ws_id)
    store.add_workspace_file(f2, workspace_id=ws_id)
    # Add 12 more files to force scrolling
    for i in range(12):
        p = lib / "ClientA" / f"item_{i:02d}.cdr"
        p.write_bytes(b"x")
        store.add_workspace_file(p, workspace_id=ws_id)

    win = MainWindow(cfg, data_paths, store)
    win.resize(1100, 640)
    win.show()
    app.processEvents()

    try:
        ne = win.workspace_inspector.note_edit
        ne.setFocus()
        app.sendEvent(ne, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_At, Qt.KeyboardModifier.ShiftModifier, "@"))
        app.processEvents()

        popup = ne._popup
        assert popup.isVisible()
        assert popup.count() == 14
        labels = [popup.item(i).text() for i in range(popup.count())]
        assert labels[0] == "dup.cdr (2024/Shared)"
        assert labels[1] == "dup.cdr (2025/Shared)"

        # Scrollbar enabled & height capped cleanly inside window
        assert popup.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        assert popup.verticalScrollBar().maximum() > 0

        win_tl = win.mapToGlobal(QPoint(0, 0))
        win_br = win.mapToGlobal(QPoint(win.width(), win.height()))
        pg = popup.frameGeometry()
        assert pg.left() >= win_tl.x()
        assert pg.top() >= win_tl.y()
        assert pg.right() <= win_br.x()
        assert pg.bottom() <= win_br.y()
    finally:
        win.close()
        app.processEvents()
        store.close()
