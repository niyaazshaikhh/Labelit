"""Tests for Jobs & Groups Polish — Phase 4.

Covers:
1. GroupsListPane live filter + "No matching jobs", Enter activation,
   F2 rename (syncing JobBoardPane), Delete confirm (cancel keeps, accept
   deletes without touching disk), and right-click / Shift+F10 context menu.
2. JobBoardPane honest save lifecycle: empty name shows inline warning
   instead of stuck "Saving…"; mocked DB write error shows clickable
   "Save failed — Retry" recovering cleanly to "✓ Saved"; Ctrl+S flushes.
3. Drag-and-drop onto JobBoardPane adds files reference-only, skips
   duplicates cleanly, and is ignored when no job is loaded.
4. _remove_file() shows inline Undo banner; clicking Undo (or focus-scoped
   Ctrl+Z) restores exact file membership AND its step_role!
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _png_bytes(size=(180, 120), color=(65, 115, 175)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "front_cover.png"
    f2 = lib / "dai_cut.png"
    f1.write_bytes(_png_bytes())
    f2.write_bytes(_png_bytes((180, 120), (150, 90, 50)))
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1300, 800)
    win.show()
    app.processEvents()
    return app, win, store, lib, [f1, f2]


def test_groups_list_filter_enter_f2_delete_and_context_menu(tmp_path: Path) -> None:
    app, win, store, _lib, [f1, _f2] = _make_window(tmp_path)
    try:
        gl = win.groups_list
        r1 = store.get_or_register_file(f1)
        g1 = store.create_group("Summer Drop", kind="job")
        g2 = store.create_group("Winter Batch", kind="group")
        store.add_file_id_to_group(g1["id"], r1["id"], step_role="design")
        gl.refresh()
        assert gl.list_widget.count() == 2

        # Live filter
        gl.filter_edit.setText("summer")
        assert gl.list_widget.count() == 1
        assert "Summer Drop" in gl.list_widget.item(0).text()
        gl.filter_edit.setText("zzzz-missing")
        assert gl.list_widget.count() == 1
        assert gl.list_widget.item(0).text() == "No matching jobs"
        gl.filter_edit.clear()
        assert gl.list_widget.count() == 2

        # Enter emits group_selected
        selected: list[str] = []
        gl.group_selected.connect(selected.append)
        gl.list_widget.setCurrentRow(0)
        gl.eventFilter(gl.list_widget, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
        assert selected

        # Context menu contents
        menu = gl.build_context_menu(g1["id"])
        labels = [a.text() for a in menu.actions() if a.text()]
        assert any("Open in Workspace" in t for t in labels)
        assert any("Open Workflow" in t for t in labels)
        assert any("Rename" in t and "F2" in t for t in labels)
        assert any("Delete" in t and "Del" in t for t in labels)

        # F2 rename updates both list and open JobBoardPane
        gl.list_widget.setCurrentRow(0)
        target_gid = gl.selected_group_id()
        win.job_board.load_group(target_gid)
        with patch("app.ui.dialog_base.ask_text", return_value=("Renamed Job 2026", True)):
            gl.eventFilter(gl.list_widget, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier))
        assert store.get_group(target_gid)["name"] == "Renamed Job 2026"
        assert "Renamed Job 2026" in win.job_board.kind_badge.text()

        # Delete cancel keeps group; accept deletes group while disk file stays untouched
        with patch("app.ui.dialog_base.ask_confirm", return_value=False):
            assert gl.delete_selected() is False
        assert store.get_group(target_gid) is not None
        with patch("app.ui.dialog_base.ask_confirm", return_value=True):
            assert gl.delete_selected() is True
        assert store.get_group(target_gid) is None
        assert f1.exists() is True
    finally:
        win.close()
        app.processEvents()


def test_job_board_honest_save_empty_name_retry_and_ctrl_s(tmp_path: Path) -> None:
    app, win, store, _lib, _files = _make_window(tmp_path)
    try:
        jb = win.job_board
        g = store.create_group("Initial Job", kind="job")
        win._switch_center_view(1)
        jb.load_group(g["id"])

        # Empty name must NOT stay stuck on "Saving…"
        jb.name_edit.setText("   ")
        assert jb._dirty is True
        ok = jb.flush_save()
        assert ok is False
        assert jb.save_btn.text() == "Job name cannot be empty"
        assert jb._save_state == "error"

        # Valid name + mocked DB failure shows clickable "Save failed — Retry"
        jb.name_edit.setText("Updated Job")
        with patch.object(store, "update_group", side_effect=RuntimeError("DB busy")):
            assert jb.flush_save() is False
        assert jb._dirty is True
        assert jb.save_btn.text() == "Save failed — Retry"
        assert jb.save_btn.isEnabled() is True
        assert "DB busy" in jb.save_btn.toolTip()

        # Clicking Retry recovers cleanly to "✓ Saved"
        jb.save_btn.click()
        assert jb._dirty is False
        assert jb.save_btn.text() == "✓ Saved"
        assert store.get_group(g["id"])["name"] == "Updated Job"

        # Ctrl+S flushes immediately when JobBoardPane is active
        jb.note_edit.setPlainText("Urgent foil note")
        assert jb._dirty is True
        win._on_ctrl_s()
        assert jb._dirty is False
        assert store.get_group(g["id"])["note"] == "Urgent foil note"
    finally:
        win.close()
        app.processEvents()


def test_job_board_drag_drop_and_remove_undo_restores_step_role(tmp_path: Path) -> None:
    app, win, store, _lib, [f1, f2] = _make_window(tmp_path)
    try:
        jb = win.job_board
        msgs: list[str] = []
        jb.status_message.connect(msgs.append)

        # Ignored when no job loaded
        assert jb.handle_dropped_paths([f1]) == 0

        g = store.create_group("Drop Job", kind="job")
        win._switch_center_view(1)
        jb.load_group(g["id"])

        # OS URL drop adds both files reference-only
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(f1)), QUrl.fromLocalFile(str(f2))])
        de = QDragEnterEvent(QPoint(20, 20), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        jb.eventFilter(jb.scroll.viewport(), de)
        assert de.isAccepted() is True
        assert jb._drop_active is True

        dp = QDropEvent(QPointF(20, 20), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        jb.eventFilter(jb.scroll.viewport(), dp)
        assert jb._drop_active is False
        assert len(store.get_group_items(g["id"])) == 2
        assert f1.exists() and f2.exists()

        # Dropping duplicate skips cleanly with summary message
        added = jb.handle_dropped_paths([f1, f2])
        assert added == 0
        assert any("already in job" in m for m in msgs)

        # Set step_role to "dai", remove f1, confirm inline Undo banner & disk untouched
        items = store.get_group_items(g["id"])
        fid1 = next(it["entity_id"] for it in items if it["name"] == "front_cover.png")
        jb._on_step_changed(fid1, "dai")
        jb._remove_file(fid1)
        assert len(store.get_group_items(g["id"])) == 1
        assert jb.undo_banner.isHidden() is False
        assert "front_cover.png" in jb.undo_msg_lbl.text()
        assert f1.exists() is True

        # Clicking Undo restores membership AND exact step_role == "dai"
        jb.undo_btn.click()
        restored = [it for it in store.get_group_items(g["id"]) if it["entity_id"] == fid1]
        assert len(restored) == 1
        assert restored[0]["step_role"] == "dai"
        assert jb.undo_banner.isHidden() is True

        # Remove again and restore via focus-scoped Ctrl+Z on MainWindow
        jb._remove_file(fid1)
        assert len(store.get_group_items(g["id"])) == 1
        jb.scroll.setFocus()
        win._undo_last_edit()
        assert len(store.get_group_items(g["id"])) == 2
    finally:
        win.close()
        app.processEvents()
