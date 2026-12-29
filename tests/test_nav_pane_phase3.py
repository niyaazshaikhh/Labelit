"""Tests for Phase 3 left EXPLORER sidebar: async resilience, network drives, error states & teardown."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.services.win_icons import WindowsIconService
from app.ui.nav_pane import (
    _EMPTY_INFO_KIND,
    _ERROR_INFO_KIND,
    _LOADING_KIND,
    _RETRY_KIND,
    _ROLE_KIND,
    ExplorerNavPane,
    _item_node_key,
)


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


def _send_key(
    widget,
    key: Qt.Key,
    text: str = "",
    mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, text)
    widget.keyPressEvent(ev)
    QApplication.processEvents()


def test_async_expand_loading_state_duplicate_guard_and_collapse_cancel(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    folder_a = tmp_path / "FolderA"
    sub_a = folder_a / "ChildA"
    sub_a.mkdir(parents=True)

    gate = threading.Event()
    calls: list[str] = []
    lock = threading.Lock()

    def controlled_lister(path_str: str) -> list[tuple[str, str]]:
        with lock:
            calls.append(path_str)
        gate.wait(timeout=2.0)
        return [("ChildA", str(sub_a))]

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        dir_lister=controlled_lister,
        local_timeout_ms=3000,
        net_timeout_ms=3000,
    )
    nav._refresh_timer.stop()
    try:
        nav._on_async_loaded(1, [{"name": "FolderA", "path": str(folder_a), "pinned": True}], [])
        app.processEvents()
        item_a = nav.tree.topLevelItem(0)

        # Expand starts async load -> shows inline loading row while staying interactive
        item_a.setExpanded(True)
        app.processEvents()
        assert nav.is_node_loading(item_a) is True
        assert nav.node_state(item_a) == "loading"
        assert item_a.child(0).data(0, _ROLE_KIND) == _LOADING_KIND

        # Duplicate rapid call does NOT spawn a second read
        nav._start_node_load(item_a)
        app.processEvents()
        assert len(calls) == 1

        # Collapse mid-load cancels/abandons pending result via generation token
        item_a.setExpanded(False)
        app.processEvents()
        assert nav.is_node_loading(item_a) is False
        assert nav.node_state(item_a) == ""

        # Release worker late -> stale result is silently discarded
        gate.set()
        time.sleep(0.05)
        app.processEvents()
        assert item_a.isExpanded() is False
        assert nav.node_state(item_a) == ""

        # Re-expand loads cleanly and caches result
        item_a.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(item_a) and item_a.childCount() == 1)
        assert item_a.child(0).text(0) == "ChildA"
        count_after_load = len(calls)

        # Collapse & re-expand hits cache (instant, no extra read)
        item_a.setExpanded(False)
        item_a.setExpanded(True)
        app.processEvents()
        assert len(calls) == count_after_load
        assert item_a.child(0).text(0) == "ChildA"
    finally:
        gate.set()
        nav.shutdown()
        app.processEvents()


def test_network_timeout_isolated_from_local_and_retry_plus_refresh_shortcuts(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    local_dir = tmp_path / "LocalC"
    local_child = local_dir / "Docs"
    local_child.mkdir(parents=True)
    net_root = r"W:\\"
    net_share = r"W:\Design"

    release_smb = threading.Event()
    smb_should_fail = {"flag": True}
    local_calls: list[str] = []
    smb_calls: list[str] = []

    def mixed_lister(path_str: str) -> list[tuple[str, str]]:
        if path_str.upper().startswith("W:"):
            smb_calls.append(path_str)
            if smb_should_fail["flag"]:
                release_smb.wait(timeout=1.5)
                raise OSError(53, "The network path was not found")
            return [("2026", r"W:\Design\2026")]
        local_calls.append(path_str)
        return [("Docs", str(local_child))]

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        dir_lister=mixed_lister,
        local_timeout_ms=2000,
        net_timeout_ms=100,
    )
    nav._refresh_timer.stop()
    try:
        nav._network_roots.add("w:\\")
        nav._on_async_loaded(
            1,
            [
                {"name": "LocalC", "path": str(local_dir), "pinned": True},
                {"name": "NetDesign", "path": net_share, "pinned": True},
            ],
            [],
        )
        app.processEvents()
        local_item = nav.tree.topLevelItem(0)
        net_item = nav.tree.topLevelItem(1)

        # Start hung SMB load on W: AND local load on C: simultaneously
        net_item.setExpanded(True)
        local_item.setExpanded(True)
        # Local finishes almost immediately even while W: is hung!
        assert _wait_until(lambda: not nav.is_node_loading(local_item) and local_item.childCount() == 1)
        assert local_item.child(0).text(0) == "Docs"

        # W: hits timeout -> shows distinct offline state + inline Retry row
        assert _wait_until(lambda: nav.node_state(net_item) == "offline", timeout_s=1.0)
        assert "Unreachable" in net_item.toolTip(0)
        kinds = [net_item.child(i).data(0, _ROLE_KIND) for i in range(net_item.childCount())]
        assert _ERROR_INFO_KIND in kinds
        assert _RETRY_KIND in kinds
        retry_item = next(
            net_item.child(i)
            for i in range(net_item.childCount())
            if net_item.child(i).data(0, _ROLE_KIND) == _RETRY_KIND
        )

        # Retry row is excluded from random type-ahead jumps
        nav.activateWindow()
        nav.tree.setFocus()
        orig_has_focus = nav.tree.hasFocus
        nav.tree.hasFocus = lambda: True  # type: ignore[method-assign]
        try:
            nav.tree._focus_item(local_item)
            _send_key(nav.tree, Qt.Key.Key_R, "r")
            assert nav.tree.currentItem() is not retry_item

            # Now recover SMB share and activate inline Retry with Enter
            smb_should_fail["flag"] = False
            release_smb.set()
            nav.tree._focus_item(retry_item)
            _send_key(nav.tree, Qt.Key.Key_Return)
            assert _wait_until(
                lambda: nav.node_state(net_item) == "ok"
                and net_item.childCount() == 1
                and net_item.child(0).text(0) == "2026"
            )

            # F5 and Ctrl+R invalidate cache and reload focused node
            prev_local_count = len(local_calls)
            nav.tree._focus_item(local_item)
            _send_key(nav.tree, Qt.Key.Key_F5)
            assert _wait_until(lambda: len(local_calls) == prev_local_count + 1)

            prev_local_count = len(local_calls)
            _send_key(nav.tree, Qt.Key.Key_R, "r", Qt.KeyboardModifier.ControlModifier)
            assert _wait_until(lambda: len(local_calls) == prev_local_count + 1)
        finally:
            nav.tree.hasFocus = orig_has_focus  # type: ignore[method-assign]
    finally:
        release_smb.set()
        nav.shutdown()
        app.processEvents()


def test_denied_empty_missing_states_and_incremental_shell_sync(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    denied_dir = tmp_path / "Denied"
    empty_dir = tmp_path / "Empty"
    missing_dir = tmp_path / "Gone"
    good_dir = tmp_path / "Good"
    good_child = good_dir / "Sub"
    for d in (denied_dir, empty_dir, good_child):
        d.mkdir(parents=True)

    def state_lister(path_str: str) -> list[tuple[str, str]]:
        if path_str == str(denied_dir):
            raise PermissionError(13, "Permission denied")
        if path_str == str(empty_dir):
            return []
        return [("Sub", str(good_child))]

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(
        win_icons,
        str(tmp_path),
        dir_lister=state_lister,
        local_timeout_ms=1000,
        net_timeout_ms=1000,
    )
    nav._refresh_timer.stop()
    try:
        nav._on_async_loaded(
            1,
            [
                {"name": "Denied", "path": str(denied_dir), "pinned": True, "exists": True},
                {"name": "Empty", "path": str(empty_dir), "pinned": True, "exists": True},
                {"name": "Gone", "path": str(missing_dir), "pinned": True, "exists": False},
                {"name": "Good", "path": str(good_dir), "pinned": True, "exists": True},
            ],
            [],
        )
        app.processEvents()
        it_denied = nav.tree.topLevelItem(0)
        it_empty = nav.tree.topLevelItem(1)
        it_missing = nav.tree.topLevelItem(2)
        it_good = nav.tree.topLevelItem(3)

        # Missing Quick Access folder shows state badge + tooltip without crashing
        assert nav.node_state(it_missing) == "missing"
        assert "missing" in it_missing.toolTip(0).lower()

        # Access denied state + inline error + Retry row
        it_denied.setExpanded(True)
        assert _wait_until(lambda: nav.node_state(it_denied) == "denied")
        assert "denied" in it_denied.toolTip(0).lower()
        assert it_denied.child(0).data(0, _ROLE_KIND) == _ERROR_INFO_KIND
        assert it_denied.child(1).data(0, _ROLE_KIND) == _RETRY_KIND

        # Empty state
        it_empty.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(it_empty) and it_empty.childCount() == 1)
        assert it_empty.child(0).data(0, _ROLE_KIND) == _EMPTY_INFO_KIND
        assert "no subfolders" in it_empty.child(0).text(0).lower()

        # Expand Good folder, then let a late async Shell update arrive mid-interaction
        it_good.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(it_good) and it_good.childCount() == 1)
        old_child = it_good.child(0)
        nav._on_async_loaded(
            2,
            [
                {"name": "Denied", "path": str(denied_dir), "pinned": True, "exists": True},
                {"name": "Empty", "path": str(empty_dir), "pinned": True, "exists": True},
                {"name": "Gone", "path": str(missing_dir), "pinned": True, "exists": False},
                {"name": "Good", "path": str(good_dir), "pinned": True, "exists": True},
                {"name": "AddedLater", "path": str(good_child), "pinned": True, "exists": True},
            ],
            [],
        )
        app.processEvents()
        # Live expanded item AND its child object MUST remain valid (no tree.clear() wipe!)
        assert it_good.child(0) is old_child
        assert old_child.text(0) == "Sub"
    finally:
        nav.shutdown()
        app.processEvents()


def test_narrowed_chevron_hit_at_depth_ge_2_and_clean_shutdown(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lvl0 = tmp_path / "L0"
    lvl1 = lvl0 / "L1"
    lvl2 = lvl1 / "L2"
    lvl3 = lvl2 / "L3"
    lvl3.mkdir(parents=True)

    win_icons = WindowsIconService()
    nav = ExplorerNavPane(win_icons, str(tmp_path))
    nav._refresh_timer.stop()
    nav.resize(280, 400)
    nav.show()
    try:
        nav._on_async_loaded(1, [{"name": "L0", "path": str(lvl0), "pinned": True}], [])
        app.processEvents()
        it0 = nav.tree.topLevelItem(0)
        it0.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(it0) and it0.childCount() == 1)
        it1 = it0.child(0)
        it1.setExpanded(True)
        assert _wait_until(lambda: not nav.is_node_loading(it1) and it1.childCount() == 1)
        it2 = it1.child(0)
        idx2 = nav.tree.indexFromItem(it2)
        vr2 = nav.tree.visualRect(idx2)
        # Blank ancestor guide space far to the left of L2's own chevron slot MUST be ignored
        assert vr2.left() > nav.tree.indentation()
        blank_guide_pt = QPoint(2, vr2.center().y())
        own_chevron_pt = QPoint(vr2.left() - 6, vr2.center().y())
        assert nav.tree._is_chevron_hit(blank_guide_pt, idx2) is False
        assert nav.tree._is_chevron_hit(own_chevron_pt, idx2) is True

        # Trigger a real async refresh & immediately call shutdown() — must exit cleanly
        nav.refresh_windows_lists()
        nav.shutdown()
        app.processEvents()
    finally:
        nav.shutdown()
        nav.close()
        app.processEvents()
