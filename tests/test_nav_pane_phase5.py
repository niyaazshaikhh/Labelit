"""Tests for Phase 5 left EXPLORER sidebar: DnD, spring-load, QA reorder, Ctrl+F filter & polish."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import WindowsIconService
from app.services.win_nav import (
    compute_drop_effect,
    is_same_or_descendant,
    resolve_collision_path,
)
from app.ui.main_window import MainWindow
from app.ui.nav_pane import _ROLE_KIND, _ROLE_LOADED, _ROLE_PATH, ExplorerNavPane, _norm_path_key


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


def test_drop_effect_and_collision_helpers(tmp_path: Path) -> None:
    # Same drive: Move by default, Ctrl forces Copy
    assert compute_drop_effect([r"C:\A\file.cdr"], r"C:\B") == "move"
    assert compute_drop_effect([r"C:\A\file.cdr"], r"C:\B", ctrl=True) == "copy"
    # Cross drive: Copy by default, Shift forces Move
    assert compute_drop_effect([r"C:\A\file.cdr"], r"W:\Design") == "copy"
    assert compute_drop_effect([r"C:\A\file.cdr"], r"W:\Design", shift=True) == "move"
    # Same or descendant check
    assert is_same_or_descendant(r"C:\A", r"C:\A") is True
    assert is_same_or_descendant(r"C:\A\B\C", r"C:\A") is True
    assert is_same_or_descendant(r"C:\AB", r"C:\A") is False
    # Collision auto-rename never overwrites
    existing = tmp_path / "cover.cdr"
    existing.write_bytes(b"orig")
    target, renamed = resolve_collision_path(tmp_path, "cover.cdr")
    assert renamed is True
    assert target.name == "cover (2).cdr"


def test_drop_validation_matrix_execute_drop_collision_and_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    src_dir = tmp_path / "Src"
    dst_dir = tmp_path / "Dst"
    sub_dir = src_dir / "Nested"
    miss_dir = tmp_path / "Missing"
    off_dir = tmp_path / "Offline"
    for d in (sub_dir, dst_dir, off_dir):
        d.mkdir(parents=True)
    src_file = src_dir / "design.cdr"
    src_file.write_bytes(b"data")
    (dst_dir / "design.cdr").write_bytes(b"existing")

    moves: list[tuple[str, str]] = []
    copies: list[tuple[str, str]] = []
    mutated: list[str] = []

    def mock_move(s: str, d: str) -> None:
        moves.append((s, d))

    def mock_copy(s: str, d: str) -> None:
        copies.append((s, d))

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        move_fn=mock_move,
        copy_fn=mock_copy,
    )
    nav._refresh_timer.stop()
    nav.fs_mutated.connect(mutated.append)
    try:
        nav._on_async_loaded(
            1,
            [
                {"name": "Src", "path": str(src_dir), "pinned": True, "exists": True},
                {"name": "Dst", "path": str(dst_dir), "pinned": True, "exists": True},
                {"name": "Missing", "path": str(miss_dir), "pinned": True, "exists": False},
                {"name": "Offline", "path": str(off_dir), "pinned": True, "exists": True},
            ],
            [],
        )
        app.processEvents()
        it_src = nav.tree.topLevelItem(0)
        it_dst = nav.tree.topLevelItem(1)
        it_miss = nav.tree.topLevelItem(2)
        it_off = nav.tree.topLevelItem(3)
        nav._set_node_visual_state(it_off, "offline", "Timed out")
        pc_item = next(
            nav.tree.topLevelItem(i)
            for i in range(nav.tree.topLevelItemCount())
            if nav.tree.topLevelItem(i).data(0, _ROLE_KIND) == "this_pc"
        )
        it_src.setData(0, _ROLE_LOADED, True)
        it_sub = nav._make_folder_item(it_src, "Nested", str(sub_dir), kind="folder", section="qa")

        # Validation matrix
        assert nav.validate_drop_target(pc_item, [str(src_file)])[0] is False
        assert nav.validate_drop_target(it_miss, [str(src_file)])[0] is False
        assert nav.validate_drop_target(it_off, [str(src_file)])[0] is False
        assert nav.validate_drop_target(it_src, [str(src_dir)])[0] is False  # self
        assert nav.validate_drop_target(it_sub, [str(src_dir)])[0] is False  # descendant
        assert nav.validate_drop_target(it_src, [str(src_file)])[0] is False  # same parent
        assert nav.validate_drop_target(it_dst, [str(src_file)])[0] is True  # valid!

        # Execute move with collision -> auto-renames to design (2).cdr, never overwrites
        assert nav.execute_drop([str(src_file)], it_dst, mode="move") is True
        assert moves == [(str(src_file), str(dst_dir / "design (2).cdr"))]
        assert str(dst_dir) in mutated and str(src_dir) in mutated

        # Undo move moves it back safely (mock_move called with reversed args)
        # Hide source existence check by temporarily using non-existent path
        temp_moved_src = tmp_path / "GhostSrc.cdr"
        nav._undo_stack.append({"kind": "move", "moves": [(str(temp_moved_src), str(dst_dir / "design (2).cdr"))]})
        assert nav.undo_last_action() is True
        assert moves[-1] == (str(dst_dir / "design (2).cdr"), str(temp_moved_src))

        # Execute copy
        assert nav.execute_drop([str(src_file)], it_dst, mode="copy") is True
        assert copies == [(str(src_file), str(dst_dir / "design (2).cdr"))]
    finally:
        nav.shutdown()
        app.processEvents()


def test_spring_load_and_qa_reorder_persistence_and_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    a_dir = tmp_path / "Alpha"
    b_dir = tmp_path / "Beta"
    c_dir = tmp_path / "Gamma"
    for d in (a_dir, b_dir, c_dir):
        d.mkdir()

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path), dir_lister=lambda _p: [])
    nav._refresh_timer.stop()
    try:
        rows = [
            {"name": "Alpha", "path": str(a_dir), "pinned": True, "exists": True},
            {"name": "Beta", "path": str(b_dir), "pinned": True, "exists": True},
            {"name": "Gamma", "path": str(c_dir), "pinned": True, "exists": True},
        ]
        nav._on_async_loaded(1, rows, [])
        app.processEvents()

        # 1. Spring-loaded auto-expand fires after timer & cancels on drag-leave
        it_a = nav.tree.topLevelItem(0)
        assert not it_a.isExpanded()
        nav.tree._spring_timer.setInterval(80)
        nav.tree._schedule_spring_load(it_a)
        nav.tree._cancel_spring_load()
        time.sleep(0.12)
        app.processEvents()
        assert not it_a.isExpanded()

        nav.tree._schedule_spring_load(it_a)
        assert _wait_until(lambda: it_a.isExpanded(), timeout_s=0.6)

        # 2. Quick Access reorder + survives 60s Shell refresh snapshot + Ctrl+Z undo
        assert nav.reorder_quick_access(_norm_path_key(str(c_dir)), 0) is True
        order_now = [nav.tree.topLevelItem(i).text(0) for i in range(3)]
        assert order_now == ["Gamma", "Alpha", "Beta"]

        # Simulated 60s Shell refresh returning original order MUST NOT snap items back
        nav._on_async_loaded(2, rows, [])
        app.processEvents()
        assert [nav.tree.topLevelItem(i).text(0) for i in range(3)] == ["Gamma", "Alpha", "Beta"]

        # Undo restores original order
        assert nav.undo_last_action() is True
        assert [nav.tree.topLevelItem(i).text(0) for i in range(3)] == ["Alpha", "Beta", "Gamma"]
    finally:
        nav.shutdown()
        app.processEvents()


def test_inline_filter_focus_scoping_restore_and_pending_new_folder_rename(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    p_alpha = lib / "Alpha"
    p_alpha_sub = p_alpha / "SpecialTag"
    p_beta = lib / "Beta"
    p_alpha_sub.mkdir(parents=True)
    p_beta.mkdir(parents=True)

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
        nav._refresh_timer.stop()
        try:
            nav._load_signals.loaded.disconnect(nav._on_async_loaded)
        except (RuntimeError, TypeError):
            pass
        nav._on_async_loaded(
            nav._shell_gen + 1,
            [
                {"name": "Alpha", "path": str(p_alpha), "pinned": True, "exists": True},
                {"name": "Beta", "path": str(p_beta), "pinned": True, "exists": True},
            ],
            [],
        )
        app.processEvents()

        it_alpha = nav.tree.topLevelItem(0)
        it_beta = nav.tree.topLevelItem(1)
        it_alpha.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(it_alpha) and it_alpha.childCount() == 1)
        it_alpha.setExpanded(False)
        app.processEvents()
        assert not it_alpha.isExpanded()

        # 1. Ctrl+F on tree opens inline filter bar (NOT center pane search)
        nav.tree.setFocus()
        orig_has_focus = nav.tree.hasFocus
        nav.tree.hasFocus = lambda: True  # type: ignore[method-assign]
        try:
            _send_key(nav.tree, Qt.Key.Key_F, "f", Qt.KeyboardModifier.ControlModifier)
            assert nav.is_filter_open() is True
            assert not win.explorer.search_edit.hasFocus()

            # Substring match temporarily expands matching parent & hides non-matching sibling
            nav.filter_edit.setText("special")
            app.processEvents()
            assert it_alpha.isHidden() is False
            assert it_alpha.isExpanded() is True
            assert it_beta.isHidden() is True
            visible = nav.tree._visible_interactive_items()
            assert it_beta not in visible

            # Zero-matches hint
            nav.filter_edit.setText("zzzz_nope")
            app.processEvents()
            assert nav.filter_count_lbl.text() == "No matches"

            # Esc closes filter & restores pre-filter expansion state (Alpha collapsed again!)
            esc_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(nav.filter_edit, esc_ev)
            app.processEvents()
            assert nav.is_filter_open() is False
            assert it_alpha.isExpanded() is False
            assert it_beta.isHidden() is False

            # 2. create_new_folder auto-enters inline rename once async reload completes
            new_path = nav.create_new_folder(it_beta)
            assert new_path is not None and Path(new_path).is_dir()
            assert _wait_until(lambda: nav.is_renaming() is True, timeout_s=1.5)
            assert nav._rename_edit is not None and nav._rename_edit.text() == Path(new_path).name
            nav.cancel_inline_rename()
        finally:
            nav.tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        win.close()
        app.processEvents()
        store.close()
