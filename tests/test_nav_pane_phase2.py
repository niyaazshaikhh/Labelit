"""Tests for Phase 2 left EXPLORER sidebar: mouse, keyboard, type-ahead, focus isolation & state preservation."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.win_icons import WindowsIconService
from app.ui.main_window import MainWindow
from app.ui.nav_pane import (
    _NON_INTERACTIVE_KINDS,
    _ROLE_KIND,
    _ROLE_PATH,
    ExplorerNavPane,
    _item_node_key,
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


def _make_sample_tree(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    alpha = tmp_path / "Alpha"
    alpha_sub = alpha / "SubOne"
    beta = tmp_path / "Beta"
    blue = tmp_path / "Blue Label"
    gamma = tmp_path / "Gamma"
    for d in (alpha_sub, beta, blue, gamma):
        d.mkdir(parents=True)

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path))
    nav._refresh_timer.stop()
    nav.resize(260, 420)
    nav.show()
    nav._on_async_loaded(
        [
            {"name": "Alpha", "path": str(alpha), "pinned": True},
            {"name": "Beta", "path": str(beta), "pinned": True},
            {"name": "Blue Label", "path": str(blue), "pinned": True},
            {"name": "Gamma", "path": str(gamma), "pinned": True},
        ],
        [],
    )
    app.processEvents()
    return app, nav, alpha, alpha_sub, beta, blue, gamma


def test_single_tab_stop_and_accessibility_metadata(tmp_path: Path) -> None:
    app, nav, *_ = _make_sample_tree(tmp_path)
    try:
        assert nav.tree.tabKeyNavigation() is False
        assert nav.tree.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert "Explorer" in nav.tree.accessibleName()
    finally:
        nav.shutdown()
        nav.close()
        app.processEvents()


def test_chevron_click_vs_row_click_vs_double_click_and_virtual_root(tmp_path: Path) -> None:
    app, nav, alpha, _alpha_sub, beta, _blue, _gamma = _make_sample_tree(tmp_path)
    emitted: list[str] = []
    errors: list[str] = []
    nav.folder_selected.connect(emitted.append)
    nav.status_message.connect(errors.append)
    try:
        tree = nav.tree
        alpha_item = tree.topLevelItem(0)
        beta_item = tree.topLevelItem(1)
        pc_item = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).data(0, _ROLE_KIND) == "this_pc"
        )
        nav.sync_to_path(str(beta), source="external")
        assert nav.active_item() is beta_item
        assert not alpha_item.isExpanded()

        # 1. Single left-click on chevron ONLY toggles expand/collapse (no nav, no active change)
        vr_alpha = tree.visualRect(tree.indexFromItem(alpha_item))
        chev_pt = QPoint(max(2, vr_alpha.left() - 8), vr_alpha.center().y())
        assert tree._is_chevron_hit(chev_pt, tree.indexFromItem(alpha_item)) is True
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, chev_pt)
        app.processEvents()
        assert alpha_item.isExpanded() is True
        assert emitted == []
        assert nav.active_item() is beta_item

        # Click chevron again -> collapses without navigating
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, chev_pt)
        app.processEvents()
        assert alpha_item.isExpanded() is False
        assert emitted == []
        assert nav.active_item() is beta_item

        # 2. Single left-click on row label navigates & updates active item
        label_pt = QPoint(vr_alpha.left() + 26, vr_alpha.center().y())
        assert tree._is_chevron_hit(label_pt, tree.indexFromItem(alpha_item)) is False
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, label_pt)
        app.processEvents()
        assert emitted == [str(alpha)]
        assert nav.active_item() is alpha_item

        # 3. Double left-click on row label toggles expand/collapse cleanly (single toggle)
        assert alpha_item.isExpanded() is False
        dbl = QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            QPointF(label_pt),
            QPointF(label_pt),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tree.mouseDoubleClickEvent(dbl)
        app.processEvents()
        assert alpha_item.isExpanded() is True
        tree.mouseDoubleClickEvent(dbl)
        app.processEvents()
        assert alpha_item.isExpanded() is False

        # 4. Clicking virtual root (This PC) toggles expand/collapse cleanly with NO error path
        pc_was_exp = pc_item.isExpanded()
        nav.activate_item(pc_item)
        assert pc_item.isExpanded() is (not pc_was_exp)
        assert errors == []
    finally:
        nav.shutdown()
        nav.close()
        app.processEvents()


def test_keyboard_matrix_enter_space_typeahead_and_skip_non_interactive(tmp_path: Path) -> None:
    app, nav, alpha, alpha_sub, beta, blue, gamma = _make_sample_tree(tmp_path)
    emitted: list[str] = []
    back_hits = 0
    fwd_hits = 0
    up_hits = 0

    def _on_back() -> None:
        nonlocal back_hits
        back_hits += 1

    def _on_fwd() -> None:
        nonlocal fwd_hits
        fwd_hits += 1

    def _on_up() -> None:
        nonlocal up_hits
        up_hits += 1

    nav.folder_selected.connect(emitted.append)
    nav.back_requested.connect(_on_back)
    nav.forward_requested.connect(_on_fwd)
    nav.up_requested.connect(_on_up)
    try:
        tree = nav.tree
        # Ensure tree reports hasFocus() in offscreen tests
        nav.activateWindow()
        tree.setFocus()
        app.processEvents()
        if not tree.hasFocus():
            # Fallback for headless offscreen environments without WM focus
            orig_has_focus = tree.hasFocus
            tree.hasFocus = lambda: True  # type: ignore[method-assign]
        else:
            orig_has_focus = None

        alpha_item = tree.topLevelItem(0)
        beta_item = tree.topLevelItem(1)
        blue_item = tree.topLevelItem(2)
        gamma_item = tree.topLevelItem(3)

        nav.sync_to_path(str(alpha), source="external")
        assert nav.active_item() is alpha_item
        assert tree.currentItem() is alpha_item

        # Down / Up move currentItem() WITHOUT changing _active_item or navigating
        _send_key(tree, Qt.Key.Key_Down)
        assert tree.currentItem() is beta_item
        assert nav.active_item() is alpha_item
        assert emitted == []

        # Down skips separator row cleanly between Gamma and This PC
        _send_key(tree, Qt.Key.Key_Down)  # Blue Label
        _send_key(tree, Qt.Key.Key_Down)  # Gamma
        assert tree.currentItem() is gamma_item
        _send_key(tree, Qt.Key.Key_Down)  # skips sep -> This PC
        assert tree.currentItem().data(0, _ROLE_KIND) not in _NON_INTERACTIVE_KINDS
        assert tree.currentItem().data(0, _ROLE_KIND) == "this_pc"

        # Home / End jump to first / last visible interactive item
        _send_key(tree, Qt.Key.Key_Home)
        assert tree.currentItem() is alpha_item
        _send_key(tree, Qt.Key.Key_End)
        assert tree.currentItem().data(0, _ROLE_KIND) not in _NON_INTERACTIVE_KINDS

        # PageUp / PageDown stay on interactive nodes
        _send_key(tree, Qt.Key.Key_PageUp)
        assert tree.currentItem().data(0, _ROLE_KIND) not in _NON_INTERACTIVE_KINDS
        _send_key(tree, Qt.Key.Key_PageDown)
        assert tree.currentItem().data(0, _ROLE_KIND) not in _NON_INTERACTIVE_KINDS

        # Right expands collapsed node, then enters first child; Left collapses / returns to parent
        _send_key(tree, Qt.Key.Key_Home)
        assert not alpha_item.isExpanded()
        _send_key(tree, Qt.Key.Key_Right)
        assert alpha_item.isExpanded() is True
        assert tree.currentItem() is alpha_item
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and nav.is_node_loading(alpha_item):
            app.processEvents()
            time.sleep(0.015)
        _send_key(tree, Qt.Key.Key_Right)
        assert Path(str(tree.currentItem().data(0, _ROLE_PATH))) == alpha_sub
        _send_key(tree, Qt.Key.Key_Left)
        assert tree.currentItem() is alpha_item
        _send_key(tree, Qt.Key.Key_Left)
        assert alpha_item.isExpanded() is False

        # Space toggles expand/collapse ONLY (never navigates or changes _active_item)
        _send_key(tree, Qt.Key.Key_Down)  # Beta
        assert tree.currentItem() is beta_item
        _send_key(tree, Qt.Key.Key_Space, " ")
        assert beta_item.isExpanded() is True
        assert emitted == []
        assert nav.active_item() is alpha_item
        _send_key(tree, Qt.Key.Key_Space, " ")
        assert beta_item.isExpanded() is False

        # Type-ahead: repeated single letter cycles Beta -> Blue Label -> Beta
        _send_key(tree, Qt.Key.Key_Home)
        _send_key(tree, Qt.Key.Key_B, "b")
        assert tree.currentItem() is beta_item
        _send_key(tree, Qt.Key.Key_B, "b")
        assert tree.currentItem() is blue_item
        _send_key(tree, Qt.Key.Key_Escape)
        assert tree.typeahead_buffer() == ""

        # Multi-character type-ahead with Space mid-buffer matches "Blue Label"
        for ch in "blue l":
            k = Qt.Key.Key_Space if ch == " " else getattr(Qt.Key, f"Key_{ch.upper()}")
            _send_key(tree, k, ch)
        assert tree.currentItem() is blue_item
        assert tree.typeahead_buffer() == "blue l"

        # 700ms timer resets buffer
        tree._typeahead_timer.timeout.emit()
        assert tree.typeahead_buffer() == ""

        # Enter activates focused node (sets _active_item & emits folder_selected)
        _send_key(tree, Qt.Key.Key_Return)
        assert nav.active_item() is blue_item
        assert emitted[-1] == str(blue)

        # Enter under This PC preserves _pending_tree_nav_key across echoed external sync
        pc_item = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).data(0, _ROLE_KIND) == "this_pc"
        )
        pc_dup = nav._make_folder_item(pc_item, "Blue Label", str(blue), kind="folder", section="pc")
        pc_item.setExpanded(True)
        tree._focus_item(pc_dup)
        _send_key(tree, Qt.Key.Key_Return)
        assert nav.active_item() is pc_dup
        assert nav.active_section() == "pc"
        nav.sync_to_path(str(blue), source="external")
        assert nav.active_item() is pc_dup

        # Backspace & Alt+Left / Alt+Right / Alt+Up emit requests
        _send_key(tree, Qt.Key.Key_Backspace)
        _send_key(tree, Qt.Key.Key_Left, mods=Qt.KeyboardModifier.AltModifier)
        _send_key(tree, Qt.Key.Key_Right, mods=Qt.KeyboardModifier.AltModifier)
        _send_key(tree, Qt.Key.Key_Up, mods=Qt.KeyboardModifier.AltModifier)
        assert back_hits == 1
        assert fwd_hits == 1
        assert up_hits == 2

        if orig_has_focus is not None:
            tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        nav.shutdown()
        nav.close()
        app.processEvents()


def test_focus_isolation_ctrl_b_and_rebuild_state_persistence(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    nested_parent = lib / "Parent"
    nested_child = nested_parent / "Child"
    nested_leaf = nested_child / "Leaf"
    nested_leaf.mkdir(parents=True)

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
        # 1. Focus isolation: typing/editing inside Note, Search & Client fields never leaks to tree
        note = win.workspace_inspector.note_edit
        note.setFocus()
        note.setPlainText("hello world")
        app.processEvents()
        prev_cur = win.nav_pane.tree.currentItem()
        _send_key(note, Qt.Key.Key_Backspace)
        _send_key(note, Qt.Key.Key_Space, " ")
        _send_key(note, Qt.Key.Key_Down)
        assert win.nav_pane.tree.currentItem() is prev_cur

        search = win.explorer.search_edit
        search.setFocus()
        search.setText("tag")
        app.processEvents()
        _send_key(search, Qt.Key.Key_Backspace)
        assert win.nav_pane.tree.currentItem() is prev_cur

        client = win.workspace_inspector.client_edit
        client.setFocus()
        client.setText("Acme")
        app.processEvents()
        _send_key(client, Qt.Key.Key_Backspace)
        assert win.nav_pane.tree.currentItem() is prev_cur

        # 2. Ctrl+B toggles EXPLORER sidebar cleanly
        assert win.left_panel.isVisible()
        win.act_toggle_folders.trigger()
        app.processEvents()
        assert not win.left_panel.isVisible()
        win.act_toggle_folders.trigger()
        app.processEvents()
        assert win.left_panel.isVisible()

        # 3. _rebuild_tree preserves nested expanded keys, scroll value, active item & focused item
        nav = win.nav_pane
        nav._refresh_timer.stop()
        try:
            nav._load_signals.loaded.disconnect(nav._on_async_loaded)
        except (RuntimeError, TypeError):
            pass
        extra_rows = [
            {"name": f"Folder{i:02d}", "path": str(lib / f"F{i:02d}"), "pinned": True}
            for i in range(18)
        ]
        for r in extra_rows:
            Path(r["path"]).mkdir(exist_ok=True)
        extra_rows.insert(0, {"name": "Parent", "path": str(nested_parent), "pinned": True})
        nav._on_async_loaded(extra_rows, [])
        app.processEvents()

        p_item = nav.tree.topLevelItem(0)
        p_item.setExpanded(True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (nav.is_node_loading(p_item) or p_item.childCount() == 0):
            app.processEvents()
            time.sleep(0.015)
        c_item = p_item.child(0)
        c_item.setExpanded(True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and nav.is_node_loading(c_item):
            app.processEvents()
            time.sleep(0.015)
        assert c_item.isExpanded()

        # Set active = Parent, keyboard focus = Child (intentionally separated)
        nav.sync_to_path(str(nested_parent), source="external")
        nav.tree._focus_item(c_item)
        sb = nav.tree.verticalScrollBar()
        sb.setValue(min(sb.maximum(), 48))
        saved_scroll = sb.value()

        # Trigger rebuild (same path as 60s refresh timer)
        nav._rebuild_tree()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and bool(nav._inflight_loads):
            app.processEvents()
            time.sleep(0.015)
        app.processEvents()

        new_p = nav._resolve_item_for_path(str(nested_parent), prefer_section="qa")
        new_c = nav._resolve_item_for_path(str(nested_child), prefer_section="qa")
        assert new_p is not None and new_p.isExpanded() is True
        assert new_c is not None and new_c.isExpanded() is True
        assert nav.active_item() is new_p
        assert nav.tree.currentItem() is new_c
        assert abs(nav.tree.verticalScrollBar().value() - saved_scroll) <= 2

        # 4. Close saves expanded keys into config.json
        p_key = _item_node_key(new_p)
        c_key = _item_node_key(new_c)
        win.close()
        app.processEvents()
        reloaded = AppConfig.load(data_paths["root"])
        assert p_key in reloaded.explorer_expanded_keys
        assert c_key in reloaded.explorer_expanded_keys
    finally:
        if win.isVisible():
            win.close()
            app.processEvents()
        store.close()
