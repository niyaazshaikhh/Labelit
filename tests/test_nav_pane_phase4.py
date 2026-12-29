"""Tests for Phase 4 left EXPLORER sidebar: capabilities, context menu, inline rename, safe CRUD & undo."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import WindowsIconService
from app.services.win_nav import get_known_user_folders, validate_windows_folder_name
from app.ui.main_window import MainWindow
from app.ui.nav_pane import (
    _RETRY_KIND,
    _ROLE_KIND,
    _ROLE_LOADED,
    _ROLE_PATH,
    ExplorerNavPane,
)


def _send_key(
    widget,
    key: Qt.Key,
    text: str = "",
    mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, text)
    widget.keyPressEvent(ev)
    QApplication.processEvents()


def _wait_until(pred, timeout_s: float = 2.0) -> bool:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(0.015)
    return bool(pred())


def test_windows_folder_name_validation_matrix() -> None:
    assert validate_windows_folder_name("")[0] is False
    assert validate_windows_folder_name("   ")[0] is False
    assert validate_windows_folder_name("bad.")[0] is False
    assert validate_windows_folder_name("bad ")[0] is False
    for ch in r'<>:"/\|?*':
        assert validate_windows_folder_name(f"a{ch}b")[0] is False
    for reserved in ("CON", "prn", "Aux.txt", "NUL", "COM1", "LPT9"):
        assert validate_windows_folder_name(reserved)[0] is False
    assert validate_windows_folder_name("Existing", ["existing", "Other"])[0] is False
    assert validate_windows_folder_name("Existing", ["existing"], current_name="existing")[0] is True
    assert validate_windows_folder_name("Valid Folder (2)", ["Other"])[0] is True


def test_capability_matrix_and_context_menu_contents(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    pinned_dir = tmp_path / "PinnedCustom"
    recent_dir = tmp_path / "RecentCustom"
    missing_dir = tmp_path / "MissingQA"
    offline_dir = tmp_path / "OfflineNet"
    reg_parent = tmp_path / "RegularParent"
    reg_child = reg_parent / "Sub"
    for d in (pinned_dir, recent_dir, offline_dir, reg_child):
        d.mkdir(parents=True)

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path))
    nav._refresh_timer.stop()
    try:
        known = get_known_user_folders()
        qa_rows = []
        if known:
            qa_rows.append({"name": known[0]["name"], "path": known[0]["path"], "pinned": True, "exists": True})
        qa_rows.extend(
            [
                {"name": "PinnedCustom", "path": str(pinned_dir), "pinned": True, "exists": True},
                {"name": "RecentCustom", "path": str(recent_dir), "pinned": False, "exists": True},
                {"name": "MissingQA", "path": str(missing_dir), "pinned": True, "exists": False},
                {"name": "OfflineNet", "path": str(offline_dir), "pinned": True, "exists": True},
            ]
        )
        nav._on_async_loaded(1, qa_rows, [])
        app.processEvents()

        top = [nav.tree.topLevelItem(i) for i in range(nav.tree.topLevelItemCount())]
        by_name = {it.text(0): it for it in top}
        pc_item = by_name["This PC"]
        drive_item = pc_item.child(0)
        sep_item = next(it for it in top if it.data(0, _ROLE_KIND) == "sep")

        # Virtual root
        c_pc = nav.node_capabilities(pc_item)
        assert c_pc.expand_toggle is True and c_pc.refresh is True
        assert not (c_pc.rename or c_pc.delete_disk or c_pc.new_folder or c_pc.pin or c_pc.unpin)

        # Drive root
        c_drv = nav.node_capabilities(drive_item)
        assert c_drv.open and c_drv.copy_path and c_drv.reveal_explorer and c_drv.refresh
        assert not (c_drv.rename or c_drv.delete_disk or c_drv.new_folder)

        # Separator / non-interactive -> panel menu
        c_sep = nav.node_capabilities(sep_item)
        assert not any([c_sep.open, c_sep.rename, c_sep.delete_disk, c_sep.copy_path])
        panel_menu, panel_acts = nav.build_context_menu(None)
        assert "refresh_all" in panel_acts and "collapse_all" in panel_acts and "reveal_active" in panel_acts
        assert panel_menu.actions()

        # Known folder
        if known:
            c_known = nav.node_capabilities(by_name[known[0]["name"]])
            assert c_known.open and c_known.new_folder and c_known.copy_path and c_known.unpin
            assert not (c_known.rename or c_known.delete_disk)

        # Missing Quick Access folder
        it_miss = by_name["MissingQA"]
        c_miss = nav.node_capabilities(it_miss)
        assert c_miss.unpin and c_miss.copy_path
        assert not (c_miss.open or c_miss.rename or c_miss.new_folder or c_miss.delete_disk)
        m_miss, a_miss = nav.build_context_menu(it_miss)
        assert not a_miss["open"].isEnabled()
        assert not a_miss["rename"].isEnabled()
        assert not a_miss["delete_disk"].isEnabled()
        assert "unpin" in a_miss and m_miss.actions()

        # Offline / denied node
        it_off = by_name["OfflineNet"]
        nav._set_node_visual_state(it_off, "offline", "Timed out")
        c_off = nav.node_capabilities(it_off)
        assert c_off.retry and c_off.refresh and c_off.copy_path
        assert not (c_off.open or c_off.rename or c_off.new_folder or c_off.delete_disk)

        # Custom QA pinned vs recent (clock)
        it_pin = by_name["PinnedCustom"]
        it_rec = by_name["RecentCustom"]
        _, a_pin = nav.build_context_menu(it_pin)
        _, a_rec = nav.build_context_menu(it_rec)
        assert a_pin["unpin"].text() == "Unpin from Quick Access"
        assert a_rec["pin"].text() == "Pin to Quick Access"
        assert "Recycle Bin" in a_pin["delete_disk"].text()
        assert "F2" in a_pin["rename"].text()
        assert "Ctrl+Shift+C" in a_pin["copy_path"].text()

        # Regular folder under This PC
        reg_item = nav._make_folder_item(pc_item, "Sub", str(reg_child), kind="folder", section="pc")
        c_reg = nav.node_capabilities(reg_item)
        assert c_reg.open and c_reg.new_folder and c_reg.rename and c_reg.delete_disk and c_reg.copy_path
    finally:
        nav.shutdown()
        app.processEvents()


def test_inline_rename_validation_cancel_ancestor_sync_and_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    parent = tmp_path / "Proj"
    target = parent / "OldName"
    child = target / "Inner"
    child.mkdir(parents=True)
    sibling = parent / "Sibling"
    sibling.mkdir()

    renames: list[tuple[str, str]] = []
    renamed_signals: list[tuple[str, str]] = []

    def mock_rename(old_p: str, new_p: str) -> None:
        renames.append((old_p, new_p))

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        rename_fn=mock_rename,
    )
    nav._refresh_timer.stop()
    nav.resize(280, 420)
    nav.show()
    nav.folder_renamed.connect(lambda o, n: renamed_signals.append((o, n)))
    try:
        nav._on_async_loaded(1, [{"name": "Proj", "path": str(parent), "pinned": True}], [])
        app.processEvents()
        p_it = nav.tree.topLevelItem(0)
        p_it.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(p_it) and p_it.childCount() == 2)
        t_it = next(p_it.child(i) for i in range(p_it.childCount()) if p_it.child(i).text(0) == "OldName")

        # Set active folder to a descendant (Inner) to test ancestor rename path sync
        nav.sync_to_path(str(child), source="external")
        nav.tree._focus_item(t_it)

        orig_has_focus = nav.tree.hasFocus
        nav.tree.hasFocus = lambda: True  # type: ignore[method-assign]
        try:
            # Start inline rename with F2
            _send_key(nav.tree, Qt.Key.Key_F2)
            assert nav.is_renaming() is True
            ed = nav._rename_edit
            assert ed is not None and ed.text() == "OldName"

            # Invalid chars / reserved name / duplicate sibling keep editor open
            for bad in ("bad:name", "CON", "trailing.", "Sibling"):
                ed.setText(bad)
                assert nav.commit_inline_rename() is False
                assert nav.is_renaming() is True
                assert nav._rename_err_label is not None and nav._rename_err_label.isVisible()

            # Layered Esc cancels inline rename (leaves tree focused)
            _send_key(ed, Qt.Key.Key_Escape)
            assert nav.is_renaming() is False
            assert renames == []

            # Commit valid rename -> updates node text, currentPath & emits signal
            _send_key(nav.tree, Qt.Key.Key_F2)
            ed.setText("NewName")
            assert nav.commit_inline_rename() is True
            assert nav.is_renaming() is False
            assert t_it.text(0) == "NewName"
            expected_new = str(parent / "NewName")
            assert renames == [(str(target), expected_new)]
            assert renamed_signals == [(str(target), expected_new)]
            assert Path(nav._current_path) == Path(expected_new) / "Inner"

            # Ctrl+Z undoes rename cleanly
            _send_key(nav.tree, Qt.Key.Key_Z, "z", Qt.KeyboardModifier.ControlModifier)
            assert t_it.text(0) == "OldName"
            assert renames[-1] == (expected_new, str(target))
            assert Path(nav._current_path) == child
        finally:
            nav.tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        nav.shutdown()
        nav.close()
        app.processEvents()


def test_new_folder_copy_path_safe_delete_and_pin_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    qa_dir = tmp_path / "ClientJob"
    pc_parent = tmp_path / "PCParent"
    pc_child = pc_parent / "TempFolder"
    qa_dir.mkdir()
    pc_child.mkdir(parents=True)

    recycled: list[str] = []
    perm_deleted: list[str] = []
    mkdirs: list[str] = []
    pin_ops: list[tuple[str, bool]] = []
    deleted_signals: list[tuple[str, str]] = []
    mutated_signals: list[str] = []
    statuses: list[str] = []
    confirm_result = {"allow": True}

    def mock_mkdir(p: Path) -> None:
        mkdirs.append(str(p))

    def mock_recycle(p: Path) -> tuple[bool, str]:
        recycled.append(str(p))
        return True, f"Moved '{p.name}' to Windows Recycle Bin."

    def mock_perm(p: Path) -> None:
        perm_deleted.append(str(p))

    def mock_confirm(*_args, **_kwargs) -> bool:
        return confirm_result["allow"]

    def mock_pin(p: Path, pin: bool) -> tuple[bool, str]:
        pin_ops.append((str(p), pin))
        return True, f"{'Pinned' if pin else 'Unpinned'} '{p.name}'."

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        mkdir_fn=mock_mkdir,
        recycle_fn=mock_recycle,
        perm_delete_fn=mock_perm,
        confirm_fn=mock_confirm,
        pin_op_fn=mock_pin,
    )
    nav._refresh_timer.stop()
    nav.folder_deleted.connect(lambda d, f: deleted_signals.append((d, f)))
    nav.fs_mutated.connect(mutated_signals.append)
    nav.status_message.connect(statuses.append)
    try:
        nav._on_async_loaded(1, [{"name": "ClientJob", "path": str(qa_dir), "pinned": True}], [])
        app.processEvents()
        qa_item = nav.tree.topLevelItem(0)
        pc_item = next(
            nav.tree.topLevelItem(i)
            for i in range(nav.tree.topLevelItemCount())
            if nav.tree.topLevelItem(i).data(0, _ROLE_KIND) == "this_pc"
        )
        pc_par_item = nav._make_folder_item(pc_item, "PCParent", str(pc_parent), kind="folder", section="pc")
        pc_par_item.setData(0, _ROLE_LOADED, True)
        pc_ch_item = nav._make_folder_item(pc_par_item, "TempFolder", str(pc_child), kind="folder", section="pc")
        pc_item.setExpanded(True)
        pc_par_item.setExpanded(True)

        orig_has_focus = nav.tree.hasFocus
        nav.tree.hasFocus = lambda: True  # type: ignore[method-assign]
        try:
            # New Folder calls mkdir_fn and emits fs_mutated
            created = nav.create_new_folder(qa_item)
            assert created is not None and len(mkdirs) == 1
            assert str(qa_dir) in mutated_signals

            # Copy Path (Ctrl+Shift+C)
            nav.tree._focus_item(qa_item)
            _send_key(
                nav.tree,
                Qt.Key.Key_C,
                "c",
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            )
            assert QApplication.clipboard().text() == str(qa_dir)

            # SAFE Delete key on QA row -> UNPIN ONLY, NEVER disk delete!
            _send_key(nav.tree, Qt.Key.Key_Delete)
            assert pin_ops == [(str(qa_dir), False)]
            assert recycled == []
            assert perm_deleted == []

            # Ctrl+Z undoes unpin -> pins back!
            _send_key(nav.tree, Qt.Key.Key_Z, "z", Qt.KeyboardModifier.ControlModifier)
            assert pin_ops[-1] == (str(qa_dir), True)

            # Delete key on PC folder with Cancel -> no delete
            confirm_result["allow"] = False
            nav.tree._focus_item(pc_ch_item)
            _send_key(nav.tree, Qt.Key.Key_Delete)
            assert recycled == []

            # Delete key on active PC folder with Confirm -> Recycle Bin + fallback to parent
            confirm_result["allow"] = True
            nav.sync_to_path(str(pc_child), source="external")
            nav.tree._focus_item(pc_ch_item)
            _send_key(nav.tree, Qt.Key.Key_Delete)
            assert recycled == [str(pc_child)]
            assert deleted_signals[-1] == (str(pc_child), str(pc_parent))
            assert Path(nav._current_path) == pc_parent

            # Shift+Delete permanent delete uses perm_delete_fn with confirm
            nav.tree._focus_item(pc_par_item)
            _send_key(nav.tree, Qt.Key.Key_Delete, "", Qt.KeyboardModifier.ShiftModifier)
            assert perm_deleted == [str(pc_parent)]
        finally:
            nav.tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.clear()
        nav.shutdown()
        app.processEvents()


def test_ctrl_z_focus_isolation_and_shift_f10_context_hook(tmp_path: Path) -> None:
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
    win.resize(1300, 760)
    win.show()
    app.processEvents()
    try:
        nav = win.nav_pane
        # Push a fake undo entry on nav pane; Ctrl+Z inside Note / Search MUST NOT consume it
        nav._push_undo({"kind": "pin", "path": str(lib), "was_pinned": True})
        assert len(nav._undo_stack) == 1

        note = win.workspace_inspector.note_edit
        note.setFocus()
        app.processEvents()
        _send_key(note, Qt.Key.Key_Z, "z", Qt.KeyboardModifier.ControlModifier)
        assert len(nav._undo_stack) == 1

        search = win.explorer.search_edit
        search.setFocus()
        app.processEvents()
        _send_key(search, Qt.Key.Key_Z, "z", Qt.KeyboardModifier.ControlModifier)
        assert len(nav._undo_stack) == 1

        # Shift+F10 opens context menu via _show_context_menu_at (once focus leaves Search!)
        nav.tree.setFocus()
        app.processEvents()
        shown: list[object] = []
        nav._show_context_menu_at = lambda it, _pos: shown.append(it)  # type: ignore[method-assign]
        orig_has_focus = nav.tree.hasFocus
        nav.tree.hasFocus = lambda: True  # type: ignore[method-assign]
        try:
            nav.tree.setCurrentItem(nav.tree.topLevelItem(0))
            _send_key(nav.tree, Qt.Key.Key_F10, "", Qt.KeyboardModifier.ShiftModifier)
            assert len(shown) == 1
        finally:
            nav.tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        win.close()
        app.processEvents()
        store.close()
